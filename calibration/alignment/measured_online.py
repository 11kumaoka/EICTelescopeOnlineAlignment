"""Measured MXTF feedback. Only the event source may activate a new snapshot."""
from contextlib import contextmanager
from decimal import Decimal
import re
import subprocess
import sys
import threading
import time

from calibration.alignment.measured_quality import assess, validate_policy
from calibration.alignment.mosaix_approval import build_candidate, publish, read
from calibration.alignment.versioned_pede import mosaix_batch_policy
from research_common import REPO, digest


def set_windows(seconds):
    """Convert the declared acquisition interval to whole 50 us windows."""
    if type(seconds) not in (int, float):
        raise ValueError("Expected a positive acquisition interval in seconds")
    windows = Decimal(str(seconds)) * 20_000
    if not windows.is_finite() or not 0 < windows < 2**64 or windows != int(windows):
        raise ValueError("max_set_seconds must be a positive multiple of 50 us")
    return int(windows)


def policy_document(alignment=None):
    policy = dict(schema="mosaix-measured-quality-v1", lifecycle=True,
                  thresholds=validate_policy(None))
    if alignment is not None and "max_set_seconds" in alignment:
        policy.update(track_limit=alignment["accepted_tracks_per_batch"],
                      max_set_windows=set_windows(alignment["max_set_seconds"]))
    return policy


def batch_key(path):
    m = re.fullmatch(r"v(\d+)-batch-(\d+)\.complete\.json", path.name)
    if not m:
        raise ValueError("Invalid measured batch name")
    return tuple(map(int, m.groups()))


class Worker:
    """One serial fitter per receiver, independent of the Run Control drain loop."""

    def __init__(self, run, manifest, log):
        self.run, self.box, self.batches = run, run/"mailbox", run/"mille"
        self.log = log
        self.policy_hash = manifest["sha256"]["measured_policy.json"]
        alignment = manifest["config"]["alignment"]
        self.size = alignment["accepted_tracks_per_batch"]
        self.policy = read(run/"measured_policy.json")
        if self.policy != policy_document(alignment) or digest(run/"measured_policy.json") != self.policy_hash:
            raise ValueError("Measured alignment policy mismatch")
        self.max_set_windows = self.policy.get("max_set_windows")
        self.finished = threading.Event()
        self.seen = set()
        self.counts = dict(batches=0, warnings=0, failed=0, updates=0, rollbacks=0, decisions=0)
        self.version = -1
        self.previous = None
        self.consecutive = 0
        self.halted = False
        self.error = None
        self.last = {}

    def summary(self):
        return dict(**self.counts, status=self.last.get("state", "collecting"),
                    applied=bool(self.counts["updates"]), version=max(0, self.version),
                    reason=self.last.get("reason", ""))

    def status(self, state, reason, **values):
        self.last = dict(run_id=self.run.name, state=state, reason=reason,
                         version=max(0, self.version), **self.counts,
                         updated_unix_ns=time.time_ns(), **values)
        publish(self.run/"online_alignment.json", self.last)

    def active(self):
        if not (self.box/"active.json").is_file():
            return None
        active = read(self.box/"active.json")
        if active["run_id"] != self.run.name or active["quality_policy_sha256"] != self.policy_hash:
            raise ValueError("Wrong receiver or policy")
        if active["version"] != self.version:
            if active["version"] != self.version + 1:
                raise ValueError("Unexpected measured version transition")
            self.version = active["version"]
            self.previous = None
            self.consecutive = 0
            if "restore_version" in active:
                self.counts["rollbacks"] += 1
                self.halted = True
                self.status("rollback", "Verified snapshot restored. Further updates frozen for review.")
            elif self.version:
                self.counts["updates"] += 1
                self.status("applied", "New geometry active. Waiting for independent post-update data.")
            else:
                self.status("collecting", "Waiting for the first complete fit.")
        return active

    def can_publish(self, active):
        return (not active.get("eos") and not self.finished.is_set()
                and not any((self.run/f).exists() for f in ("stop.json", "input_end.json", "boundary.json"))
                and active == read(self.box/"active.json")
                and digest(self.run/"measured_policy.json") == self.policy_hash)

    def job(self, path):
        return self.box/"jobs"/path.name.removesuffix(".complete.json")

    def fit_pending(self):
        # The child owns the Pede process and its timeout. It never publishes candidates.
        timing = [] if self.max_set_windows is None else ["--max-set-windows", str(self.max_set_windows)]
        subprocess.run([sys.executable, "-B", "-m", "calibration.alignment.versioned_pede",
                        "--mosaix", "--once", "--build", str(REPO/"build/step1"),
                        "--jobs", str(self.box/"jobs"), "--batches", str(self.batches),
                        "--tracks", str(self.size), *timing], cwd=REPO, stdin=subprocess.DEVNULL,
                       stdout=self.log, stderr=subprocess.STDOUT, check=True)

    def decide(self, active, training, held, post=False):
        version, n = batch_key(training)
        _, h = batch_key(held)
        job = self.job(training)
        fit = read(job/"result.json")
        self.status("evaluating", "Checking a later, disjoint sample of full-layer tracks.")
        decision = assess(training, held, fit, post=post, consecutive=self.consecutive,
                          policy=self.policy["thresholds"])
        self.counts["decisions"] += 1
        self.consecutive = decision["consecutive"]
        outcome = decision["status"]
        evidence = dict(run_id=self.run.name, version=self.version,
                        snapshot_sha256=active["snapshot_sha256"], policy=self.policy,
                        policy_sha256=self.policy_hash, decision=decision, status=outcome,
                        training_version=version, training_batch=n, holdout_batch=h,
                        holdout_sha256=digest(held), training_sha256=digest(training))
        parent = self.box/f"parent-{self.version}.json"
        candidate = None
        if post:
            path = self.box/f"post-v{self.version}.json"
            evidence.update(confirmed=outcome == "retained", sufficient=decision["holdout_validated"],
                            last_good_version=version, state="degraded" if outcome == "rollback" else outcome)
            if outcome == "rollback":
                old = read(self.box/f"v{version}.json")
                if version:
                    evidence["prior_sha256"] = digest(self.box/f"post-v{version}.json")
                candidate = dict(schema="mosaix-rollback-v1", applied=False, parent_version=self.version,
                                 restore_version=version, restore_snapshot_sha256=old["snapshot_sha256"],
                                 policy_sha256=self.policy_hash,
                                 **{k: active[k] for k in ("identity", "run_number", "run_id", "snapshot_sha256")})
                evidence.update(degradation=["chi2"], rollback=dict(candidate))
            if not evidence["sufficient"]:
                path = self.job(held)/"post-inconclusive.json"
        else:
            directory = job/"quality"
            directory.mkdir()
            path = directory/"decision.json"
            if outcome == "quality_approved" and self.can_publish(active):
                candidate = build_candidate(self.box, self.batches, version, n)
                candidate.update(schema="mosaix-measured-approval-v1", status=outcome,
                                 automatic_approval=True, holdout_validated=True,
                                 approved_unix_ns=time.time_ns())
                evidence.update(approved_candidate=dict(candidate), automatic_approval=True)
        if candidate and (not decision["holdout_validated"] or not all(decision["checks"].values())
                          or decision["metrics"]["holdout_receipt_sha256"] != digest(held)
                          or decision["metrics"]["training_receipt_sha256"] != digest(training)):
            raise ValueError("Unverified measured feedback")
        publish(path, evidence, exclusive=True)
        if candidate and self.can_publish(active):
            candidate["post_sha256" if post else "quality_sha256"] = digest(path)
            publish(parent, candidate, exclusive=True)
            self.status("approved", "Rollback pending" if post else "Awaiting a new TF boundary")
        elif candidate or outcome == "quality_approved":
            self.status("rejected", "Run closed before publication")
        else:
            if outcome == "converged":
                self.halted = True
            self.status("applied" if outcome == "retained" else outcome, decision["reason"],
                        metrics=decision["metrics"])
        return outcome

    def consume(self, path):
        version, n = batch_key(path)
        active = self.active()
        doc = read(path)
        if (not active or doc["run_id"] != self.run.name or doc["version"] != version
                or doc["batch_sequence"] != n
                or mosaix_batch_policy(doc) != (self.size, self.max_set_windows)
                or doc["identity"] != active["identity"] or doc["run_number"] != active["run_number"]
                or doc["snapshot_sha256"] != read(self.box/f"v{version}.json")["snapshot_sha256"]):
            raise ValueError("Unexpected measured batch lineage")
        fit = read(self.job(path)/"result.json")
        if fit["receipt_sha256"] != digest(path) or fit["fit_id"] != doc["fit_id"]:
            raise ValueError("Mismatched measured fit")
        self.counts["batches"] += 1
        self.counts["warnings"] += int(fit["status"] == "fitted_with_warnings")
        self.counts["failed"] += int(fit["status"] == "failed")
        if (version != self.version or self.halted or (self.box/f"parent-{version}.json").exists()):
            return
        # A fresh batch after activation must confirm the pose before another correction.
        if version and not (self.box/f"post-v{version}.json").exists():
            train = self.batches/f"v{active['parent_version']}-batch-{active['batch_sequence']}.complete.json"
            self.decide(active, train, path, post=True)
            return
        if self.previous is None:
            self.previous = path
            if fit["status"] != "fitted":
                self.status("rejected", fit.get("error") or fit.get("warning") or "Fit unavailable")
            else:
                self.status("collecting", "Fit ready. Waiting for independent validation tracks.")
            return
        outcome = self.decide(active, self.previous, path)
        # Every complete batch is fitted. Only a later, untouched sample tests each fit.
        # Do not reuse a plateau witness towards a second convergence confirmation.
        self.previous = None if outcome in ("plateau", "converged", "quality_approved") else path

    def poll(self):
        self.active()
        if any(self.box.glob("rejection-*.json")):
            raise ValueError("Receiver rejected a measured publication. Inspect mailbox/rejection-*.json")
        pending = sorted(set(self.batches.glob("v*-batch-*.complete.json")) - self.seen, key=batch_key)
        if not pending:
            return
        self.fit_pending()
        for path in pending:
            self.consume(path)
            self.seen.add(path)

    def loop(self):
        try:
            self.status("collecting", "Waiting for receiver")
            while not self.finished.wait(.25):
                self.poll()
            self.poll()  # Last fits are kept. Never publish an update after the cutoff.
            self.status(self.last["state"], self.last["reason"], closed=True,
                        metrics=self.last.get("metrics", {}))
        except Exception as exc:
            self.error = exc
            self.status("failed", f"{type(exc).__name__}: {exc}")


@contextmanager
def supervise(run, manifest, log):
    worker = Worker(run, manifest, log)
    thread = threading.Thread(target=worker.loop, name="measured-mosaix")
    thread.start()
    try:
        yield worker
    finally:
        worker.finished.set()
        thread.join()
    if worker.error:
        raise RuntimeError(f"Measured worker failed: {worker.error}") from worker.error

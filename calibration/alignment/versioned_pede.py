"""Run Pede for sealed versioned Mille files in a separate, serial worker."""

import argparse
from itertools import combinations
import json
import math
import os
import re
import shutil
from pathlib import Path
import subprocess
import time

import numpy as np

from calibration.alignment.mille import profile, records
from calibration.alignment.pede import read_pede
from calibration.alignment.mosaix import LABELS as LABELS, parse_result, model, estimates
from calibration.alignment import mosaix_gauge
from calibration.reconstruction.operations import environment
from geometry.mosaix import LAYERS, MAX_LAYERS, MIN_LAYERS
from research_common import digest, prefix, write_json


def publish_json(path, data):
    temporary = path.with_suffix(".partial")
    with temporary.open("x") as stream:
        json.dump(data, stream, indent=2, allow_nan=False)
        stream.write("\n")
    temporary.replace(path)


def _check_rigid_rows(block, identity, mapping):
    """Check each ordered layer pair, including a missing layer or zero derivatives.

    Mille omits zero coefficients. An individual track parallel to the beam
    can carry no X derivative even when other tracks determine that axis.
    """
    active = sorted(identity.get("active_layers", range(LAYERS)))
    n = len(block)//2
    if len(block) != 2*n or not identity.get("min_layers", len(active)) <= n <= len(active):
        raise ValueError("Invalid MOSAIX measurement count")
    targets = {layer for layer, _ in mapping.values()}
    pairs = []
    for i in range(0, len(block), 2):
        keys = block[i][3].keys() | block[i+1][3].keys()
        if not keys <= mapping.keys():
            raise ValueError("Unexpected MOSAIX label")
        pair = {mapping[key][0] for key in keys}
        if len(pair) > 1:
            raise ValueError("Mixed MOSAIX layers in one measurement")
        pairs.append(next(iter(pair), None))
    # For a fixed reference both rows have only local derivatives. A movable
    # layer has at least the transverse translation derivatives.
    for used in combinations(active, n):
        if identity.get("require_endpoints") and (used[0], used[-1]) != (active[0], active[-1]):
            continue
        if pairs == [i if i in targets else None for i in used]:
            return
    raise ValueError("MOSAIX measurement order or required endpoint mismatch")


class UnobservableSet(ValueError):
    """Well-formed tracks with insufficient information for the specified model."""


def independent_solution(binary, labels, count, mosaix, layer_count=LAYERS, min_layers=None,
                         require_endpoints=False, *, identity=None, projection=None):
    """Return physical parameters and the normal matrix in *independent* coordinates."""
    normal = np.zeros((len(labels), len(labels)))
    rhs = np.zeros(len(labels))
    observed = set()
    decoded = 0
    rigid = identity is not None and (projection is not None or identity.get("mode") == "xyzrxyz")
    if rigid:
        mapping = model(identity)
        if list(mapping) != labels or (not identity.get("fixed_layers", [0, 5]) and projection is None):
            raise ValueError("MOSAIX rigid model or gauge mismatch")
    for block in records(binary):
        decoded += 1
        keys = {key for row in block for key in row[3]}
        if rigid:
            _check_rigid_rows(block, identity, mapping)
        elif mosaix:
            expected = set(labels)
            # The writer sorts by layer. The two measurements at each fixed
            # endpoint have local derivatives only, even in partial tracks.
            if require_endpoints and any(row[3] for row in block[:2] + block[-2:]):
                raise ValueError("Missing fixed MOSAIX endpoint in Mille record")
            n, remainder = divmod(len(block), 2)
            minimum = layer_count if min_layers is None else min_layers
            if remainder or not MIN_LAYERS <= minimum <= n <= layer_count:
                raise ValueError("Invalid MOSAIX measurement count or labels")
            if n < layer_count:
                # Each omitted target removes its complete group of labels.
                # Unlabelled layers can be absent only if they are not required.
                groups = {key // 100 for key in expected - keys}
                missing = layer_count - n
                if len(groups) > missing:
                    raise ValueError("Too many missing MOSAIX target layers")
                if require_endpoints and len({key // 100 for key in keys}) > n - 2:
                    raise ValueError("Partial record lacks a fixed MOSAIX endpoint")
                expected = {key for key in expected if key // 100 not in groups}
            if keys != expected:
                raise ValueError("Invalid MOSAIX measurement count or labels")
        observed.update(keys)
        info, values, _ = profile(block, labels, require_global_rank=False)
        normal += info
        rhs += values
    if projection is not None:
        normal = projection.T @ normal @ projection
        rhs = projection.T @ rhs
    if rigid:
        normal = (normal + normal.T) / 2
    if decoded != count or not observed.issubset(labels):
        raise ValueError("Versioned Mille record count or label map mismatch")
    if not all(math.isfinite(x) for x in (*rhs, *normal.flat)):
        raise ValueError("Non-finite Mille fit")
    rank = np.linalg.matrix_rank(normal)
    if rank != len(normal):
        raise UnobservableSet(f"Versioned Mille rank mismatch ({rank}/{len(normal)})")
    if observed != set(labels):
        raise ValueError("Versioned Mille label map mismatch")
    if rigid:
        np.linalg.cholesky(normal)  # no priors or pseudoinverse to mask a weak direction
    expected = np.linalg.solve(normal, rhs)
    if projection is not None:
        expected = projection @ expected
    return expected, normal


def normalized_spectrum(normal):
    # Normalize profiled design columns to unit norm, removing mm/rad scale.
    norm = np.sqrt(np.diag(normal))
    if not np.all(np.isfinite(norm) & (norm > 0)):
        raise ValueError("Unobservable parameter")
    eigenvalues = np.linalg.eigvalsh(normal / np.outer(norm, norm))
    if eigenvalues[0] <= 0:
        raise ValueError("Non-positive normalized information")
    return dict(eigenvalues=eigenvalues.tolist(), condition_number=float(eigenvalues[-1]/eigenvalues[0]))


def _covariance(normal, projection):
    cov = np.linalg.inv(normal)
    return cov if projection is None else projection @ cov @ projection.T


def pede_errors(normal, identity, projection=None):
    # Keep the original translation-only cross-check and its fixture contract.
    if projection is not None or identity.get("mode", "yz") in ("yz", "xyzrxyz"):
        return np.sqrt(_covariance(normal, projection).diagonal())
    # run_pede gives every free parameter a unit pre-sigma. Pede reports
    # errors from the stabilized inversion, even without regularization.
    return np.sqrt(np.linalg.inv(normal + np.eye(len(normal))).diagonal())


def _check_multiplier_log(log, parameters, independent):
    # Pede prints eight-character field names. Its KKT system has one extra
    # unknown per equality, while the physical fit loses one degree of freedom.
    constraints = parameters - independent
    dimensions = {"nVarGlob": parameters, "nConstra": constraints,
                  "nFitPar": parameters + constraints}
    if "Constraints handled by Lagrange multipliers" not in log or any(
            not re.search(rf"^\s*{field}\s*=\s*{size}\s*=", log, re.MULTILINE)
            for field, size in dimensions.items()):
        raise ValueError(f"Pede did not use the required all-layer gauge ({dimensions})")


def mosaix_batch_policy(doc):
    """Return the configured limits of a sealed, eligible MOSAIX set.

    A timed close changes the actual batch_size, never the configured limit.
    Require all timing fields together so damaged receipts cannot fall back
    to the fixed-count protocol.
    """
    keys = {"track_limit", "max_set_windows", "first_window", "last_window", "close_reason"}
    count = doc["accepted_tracks"]
    if (type(count) is not int or count <= 0 or type(doc["batch_size"]) is not int
            or doc["batch_size"] != count or len(doc["events"]) != count):
        raise ValueError("Invalid MOSAIX sealed track count")
    if keys.isdisjoint(doc):
        return count, None
    if not keys.issubset(doc):
        raise ValueError("Missing MOSAIX timing fields")
    limit, windows = doc["track_limit"], doc["max_set_windows"]
    first, last = doc["first_window"], doc["last_window"]
    if (any(type(n) is not int or not 0 <= n < 2**64 for n in (limit, windows, first, last))
            or not 0 <= last-first < windows or count > limit
            or doc["close_reason"] != ("count" if count == limit else "time")):
        raise ValueError("Invalid timed MOSAIX set")
    return limit, windows


def solve_batch(receipt, job, labels, count, build, timeout, *, mosaix=False, max_set_windows=None):
    started_ns = time.time_ns()
    metadata = json.loads(receipt.read_text())
    version = metadata["version"]
    ordinal = metadata["batch_sequence"]
    stem = f"v{version}-batch-{ordinal}"
    binary = receipt.with_name(stem + ".mille.dat")
    events = metadata["events"]
    if mosaix:
        if mosaix_batch_policy(metadata) != (count, max_set_windows):
            raise ValueError("MOSAIX batch does not match configured limits")
        count = metadata["accepted_tracks"]
        mapping = model(metadata.get("identity", {}))
        schema = "mosaix-versioned-mille-batch-v1"
        identities = [(e["run_number"], e["tf_id"], e["event_number"], e["track_index"]) for e in events]
        if (metadata["batch_size"] != count or labels != list(mapping)
                or metadata["status"] != "pending" or metadata["applied"] is not False
                or any(e["version"] != version or e["run_number"] != metadata["run_number"]
                       or e["record"] != i for i, e in enumerate(events))
                or any(type(k) is not int or k < 0 for identity in identities for k in identity)):
            raise ValueError("Invalid MOSAIX batch identity")
    else:
        schema = "telescope-versioned-mille-batch-v1"
        identities = [(e["run_number"], e["event_number"]) for e in events]
        if len({e["input_sequence"] for e in events}) != count:
            raise ValueError("Duplicate SVT input sequence")
    if (metadata["schema"] != schema
            or metadata["pede_eligible"] is not True
            or metadata["accepted_tracks"] != count
            or type(version) is not int or version < 0
            or type(ordinal) is not int or ordinal < 0
            or receipt.name != stem + ".complete.json"
            or binary.resolve() != Path(metadata["mille"]).resolve()
            or len(identities) != count or len(set(identities)) != count):
        raise ValueError("Invalid or incomplete versioned Mille receipt")

    before = digest(binary)
    if mosaix and "fit_id" in metadata and (metadata["binary_sha256"] != before
                                             or metadata["parent_version"] != version):
        raise ValueError("MOSAIX binary or parent changed since sealing")
    identity = metadata.get("identity", {})
    if mosaix and identity.get("max_outliers"):
        from calibration.alignment.mosaix import check_measurement_layers
        for block, event in zip(records(binary), events, strict=True):
            check_measurement_layers(event, block, mapping, identity)
    free = mosaix and identity.get("fixed_layers") == []
    projection = None
    options = {}
    if free:
        x = metadata["layer_x_mm"]
        if (not isinstance(x, list) or not MIN_LAYERS <= len(x) <= MAX_LAYERS
                or any(type(v) not in (int, float) or not math.isfinite(v) for v in x)):
            raise ValueError("Invalid MOSAIX layer centers")
        projection = mosaix_gauge.basis(identity, x)
        options["constraints"] = mosaix_gauge.steering(identity, x)
    if free or (mosaix and identity.get("mode") == "xyzrxyz"):
        options["presigma"] = 0.0
    expected, normal = independent_solution(
        binary, labels, count, mosaix, len(metadata.get("identity", {}).get("active_layers", range(LAYERS))),
        identity.get("min_layers"), identity.get("require_endpoints", False),
        identity=identity if mosaix else None, projection=projection)

    try:
        fitted, status, pede_seconds = run_pede(binary, before, job, labels, build, timeout,
                                                {"receipt": str(receipt)}, **options)
    finally:
        if digest(binary) != before:
            raise ValueError("Published Mille binary changed during Pede")
    if set(fitted) != set(labels) or not np.allclose([fitted[k] for k in labels], expected,
                                                   rtol=1e-4 if mosaix else 1e-5, atol=2e-8):
        raise ValueError("Pede differs from the batch's independent normal-equation calculation")
    extra = {}
    state = "fitted"
    if mosaix:
        _, errors = parse_result(job / "millepede.res", mapping)
        log = (job / "millepede.log").read_text()
        if "No rank defect of the symmetric matrix" not in log:
            raise ValueError("Pede rank check failed")
        if free:
            _check_multiplier_log(log, len(labels), len(normal))
        expected_errors = pede_errors(normal, identity, projection)
        observed_errors = np.array([errors[k] for k in labels])
        bad = ~np.isclose(observed_errors, expected_errors, rtol=1e-4, atol=0)
        if bad.any():
            i = int(np.flatnonzero(bad)[0])
            layer, axis = mapping[labels[i]]
            raise ValueError(f"Unexpected MOSAIX parameter errors ({bad.sum()}/{len(labels)}). "
                             f"First mismatch L{layer} {axis} label {labels[i]}, "
                             f"Pede={observed_errors[i]:.9g}, independent={expected_errors[i]:.9g}")
        if status[0] == "1":
            state = "fitted_with_warnings"
        covariance = _covariance(normal, projection)
        sigma = np.sqrt(covariance.diagonal())
        eigenvalues = np.linalg.eigvalsh(normal)
        extra = dict(rank=int(np.linalg.matrix_rank(normal)), binary_sha256=before,
                     normalized_normal=normalized_spectrum(normal),
                     normal_eigenvalues=eigenvalues.tolist(), data_only_errors=sigma.tolist(),
                     condition_number=float(np.linalg.cond(normal)),
                     correlation=(covariance/np.outer(sigma, sigma)).tolist(),
                     warning=" ".join(status[1:]) if status[0] == "1" else None,
                     estimates=estimates(mapping, fitted, errors))
        if free:
            extra["gauge"] = dict(frame="zero_means_and_translation_trends", layer_x_mm=x,
                                  constraints=len(labels)-len(normal), free_parameters=len(normal))
    return {**extra, "status": state, "parent_version": version, "batch_sequence": ordinal,
            "parameters": fitted, "pede_status": status[0],
            "holdout_validated": False, "applied": False,
            "fit_started_unix_ns": started_ns, "fit_finished_unix_ns": time.time_ns(),
            "pede_seconds": pede_seconds}


def _steering(labels, constraints, presigma):
    steering = "Cfiles\nmille.dat\n\nentries 5\nmethod inversion 3 0.001\n"
    if constraints:
        # The pinned Pede elimination path can return wrong marginal errors
        # when expanding the reduced inverse. Solve the exact KKT system so
        # the physical covariance stays in the original label basis.
        steering += "withmultipliers\n"
    steering += "\nParameter\n" + "".join(f"{label} 0.0 {presigma}\n" for label in labels)
    if constraints:
        steering += "\n" + constraints + "\n"
    return steering + "\nprintcounts\nend\n"


def run_pede(binary, before, job, labels, build, timeout, provenance, *,
             constraints="", presigma=1.0):
    """Fit a checked Mille file in a fresh directory without applying any corrections."""
    # Pede's steering parser reads unquoted filenames, so use a job-local name.
    local = job / "mille.dat"
    shutil.copyfile(binary, local)
    if digest(local) != before:
        raise ValueError("Mille file changed before Pede")
    (job / "pede.txt").write_text(_steering(labels, constraints, presigma))
    command = [str(prefix() / "bin/pede"), "pede.txt"]
    write_json(job / "command.json", {"argv": command, **provenance, "mille_sha256": before})
    env = environment(build)
    env.setdefault("OMP_NUM_THREADS", "1")
    with (job / "stdout.log").open("x") as log:
        with subprocess.Popen(command, cwd=job, env=env, stdout=log,
                              stderr=subprocess.STDOUT) as process:
            try:
                start_ns = last_alive = time.time_ns()
                start = time.monotonic()
                publish_json(job / "process.json", {"worker_pid": os.getpid(), "pede_pid": process.pid,
                                                     "pede_started_unix_ns": start_ns})
                while True:
                    try:
                        code = process.wait(timeout=min(0.01, timeout))
                        break
                    except subprocess.TimeoutExpired:
                        last_alive = time.time_ns()
                        if time.monotonic() - start >= timeout:
                            raise subprocess.TimeoutExpired(command, timeout)

            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                pede_seconds = time.monotonic() - start
                publish_json(job / "exit.json", {"exit_code": process.returncode,
                                                  "pede_finished_unix_ns": time.time_ns(),
                                                  "pede_alive_unix_ns": last_alive,
                                                  "pede_seconds": pede_seconds})
        if code:
            raise subprocess.CalledProcessError(code, command)
    status = (job / "millepede.end").read_text().split()
    if not status or status[0] not in {"0", "1"} or digest(local) != before:
        raise ValueError("Pede failed or Mille binary changed")
    fitted = read_pede(job / "millepede.res")
    return fitted, status, pede_seconds


def active_state(mailbox):
    return json.loads((mailbox / "active.json").read_text())


def obsolete(metadata, mailbox):
    return (metadata["version"] != active_state(mailbox)["version"]
            or (mailbox / f'parent-{metadata["version"]}.json').exists())


def validate_and_publish(args, receipt, job, result, config, identities):
    from calibration.alignment.svt_holdout import validate_svt_batch

    metadata = json.loads(receipt.read_text())
    parent = result["parent_version"]
    mailbox = args.mailbox
    state = active_state(mailbox)
    if obsolete(metadata, mailbox):
        return {**result, "status": "stale"}
    geometry = args.geometry if parent == 0 else mailbox / f"geometry-{parent}.xml"
    training = [(event["run_number"], event["event_number"]) for event in metadata["events"]]
    trial = {label: value * args.relaxation for label, value in result["parameters"].items()}
    validation_started = time.monotonic()
    passed, xml, corrections = validate_svt_batch(
        job, args.build.resolve(), geometry, args.holdout, identities, training, args.config, config, trial)
    result["validation_seconds"] = time.monotonic() - validation_started
    result["trial_parameters"] = trial
    result["holdout_validated"] = passed
    if not passed:
        return {**result, "status": "rejected"}
    if obsolete(metadata, mailbox):
        return {**result, "status": "stale"}
    # The mailbox is run-specific. Publish parent XML before the atomic candidate link.
    staged_xml = mailbox / f"geometry-{parent + 1}.xml"
    with staged_xml.open("xb") as stream:
        stream.write(xml.read_bytes())
    candidate = job / "validated-candidate.json"
    write_json(candidate, {"schema": "telescope-validated-alignment-v1",
                           "run_id": state["run_id"], "parent_version": parent,
                           "validated": True, "identity": state["identity"],
                           "geometry_sha256": digest(xml), "corrections": corrections})
    destination = mailbox / f"parent-{parent}.json"
    temporary = mailbox / f".candidate-{os.getpid()}.partial"
    with temporary.open("xb") as stream:
        stream.write(candidate.read_bytes())
    try:
        destination.hardlink_to(temporary)
    finally:
        temporary.unlink()
    return {**result, "status": "published", "published_unix_ns": time.time_ns()}


def fit_mosaix(args, receipt, job):
    # The immutable receipt is the pending state until a worker claims this job.
    result = dict(status="running", applied=False, fit_started_unix_ns=time.time_ns(),
                  pede_status=None, warning=None, estimates=[])
    try:
        m = json.loads(receipt.read_text())
        result.update(run_number=m["run_number"], parent_version=m["version"],
                      batch_sequence=m["batch_sequence"], accepted_tracks=m["accepted_tracks"])
        if "fit_id" in m:
            result.update({k: m[k] for k in ("identity", "run_id", "snapshot_sha256", "fit_id", "binary_sha256")})
            result["receipt_sha256"] = digest(receipt)
        publish_json(job / "result.json", result)
        result.update(solve_batch(receipt, job, list(model(m.get("identity", {}))), args.tracks, args.build.resolve(),
                                  args.timeout, mosaix=True, max_set_windows=getattr(args, "max_set_windows", None)))
        result["res_sha256"] = digest(job/"millepede.res")
    except Exception as error:
        # Only a verified rank deficit can be reported as an unobservable set.
        if isinstance(error, UnobservableSet):
            result["failure_kind"] = "rank_deficient"
        # Isolate malformed records, failed external processes and timeouts to this job.
        result.update(status="failed", error=f"{type(error).__name__}: {error}")
    for name in ("process.json", "exit.json"):
        if (job / name).exists():
            result.update(json.loads((job / name).read_text()))
    end = job / "millepede.end"
    if end.exists() and (fields := end.read_text().split()):
        result["pede_status"] = fields[0]
        result["pede_message"] = " ".join(fields[1:])
    result["fit_finished_unix_ns"] = time.time_ns()
    publish_json(job / "result.json", result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batches", required=True, type=Path)
    parser.add_argument("--jobs", required=True, type=Path)
    parser.add_argument("--build", required=True, type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--config", type=Path)
    mode.add_argument("--mosaix", action="store_true", help="Fit MOSAIX batches without publication")
    parser.add_argument("--tracks", default=1000, type=int)
    parser.add_argument("--max-set-windows", type=int, help="Measured MOSAIX set duration in acquisition windows")
    parser.add_argument("--timeout", default=300, type=float)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--mailbox", type=Path)
    parser.add_argument("--holdout", type=Path)
    parser.add_argument("--geometry", type=Path)
    parser.add_argument("--relaxation", type=float, default=1.,
                        help="Fraction of the fitted displacement to test on holdout events")
    args = parser.parse_args()
    if any((args.mailbox, args.holdout, args.geometry)) and not all((args.mailbox, args.holdout, args.geometry)):
        parser.error("Validation requires --mailbox, --holdout and --geometry")
    if not 0. < args.relaxation <= 1.:
        parser.error("--relaxation must be greater than zero and at most one")
    if args.max_set_windows is not None and (not args.mosaix or args.max_set_windows <= 0):
        parser.error("--max-set-windows requires MOSAIX and a positive window count")
    if args.mosaix and args.mailbox:
        parser.error("MOSAIX fitting does not accept a publication mailbox")
    identities = None
    if args.mailbox:
        from calibration.alignment.svt_holdout import holdout_identities
        args.mailbox = args.mailbox.resolve()
        args.holdout = args.holdout.resolve()
        args.geometry = args.geometry.resolve()
        identities = holdout_identities(args.holdout)
    if not args.mosaix:
        config_bytes = args.config.read_bytes()
        import hashlib
        config_sha = hashlib.sha256(config_bytes).hexdigest()
        config = json.loads(config_bytes)
        labels = [item["label"] for item in config["parameters"]]
        if not labels or any(type(k) is not int or k <= 0 for k in labels) or len(labels) != len(set(labels)):
            parser.error("Unique positive labels are required")
    if not math.isfinite(args.timeout) or min(args.tracks, args.timeout) <= 0:
        parser.error("Positive batch size and timeout are required")
    jobs = args.jobs.resolve()
    jobs.mkdir(parents=True, exist_ok=True)
    claimed = set()
    while True:
        batches = args.batches.resolve()
        if batches.is_dir():
            with os.scandir(batches) as entries:
                for entry in entries:
                    if entry.name in claimed or not entry.name.endswith(".complete.json") or not entry.is_file():
                        continue
                    job = jobs / entry.name.removesuffix(".complete.json")
                    if args.mosaix:
                        claimed.add(entry.name)
                    try:
                        job.mkdir()
                    except FileExistsError:
                        continue
                    receipt = Path(entry.path)
                    if args.mosaix:
                        fit_mosaix(args, receipt, job)
                        continue
                    try:
                        metadata = json.loads(receipt.read_text()) if args.mailbox else None
                        if args.mailbox and obsolete(metadata, args.mailbox):
                            result = {"status": "stale", "applied": False}
                        else:
                            if args.mailbox:
                                identity = active_state(args.mailbox)["identity"]
                                if (identity != metadata.get("identity")
                                        or identity["base_geometry_sha256"] != digest(args.geometry)
                                        or identity["alignment_config_sha256"] != config_sha):
                                    raise ValueError("Run geometry or alignment configuration identity mismatch")
                            result = solve_batch(receipt, job, labels, args.tracks,
                                                 args.build.resolve(), args.timeout)
                            if args.mailbox:
                                result = validate_and_publish(args, receipt, job, result, config, identities)
                    except (OSError, ValueError, KeyError, TypeError, RuntimeError, AssertionError,
                            subprocess.SubprocessError, np.linalg.LinAlgError) as error:
                        result = {"status": "failed", "error": str(error), "applied": False}
                    write_json(job / "result.json", result)
        if args.once:
            return
        time.sleep(0.025 if args.mosaix else 0.25)


if __name__ == "__main__":
    main()

"""Online alignment by immutable acquisition interval, with independent ACTS replays."""
import argparse
import errno
import json
import math
import os
from pathlib import Path
import shutil
import sys
import threading
import time

from calibration.alignment import set_fit
from calibration.alignment.set_backlog import Backlog
from calibration.alignment.set_intervals import extract, intervals, read
from calibration.reconstruction import set_replay
from calibration.reconstruction.set_residuals import valid_residuals
from geometry.mosaix import Geometry
from research_common import REPO, digest
from visualization.mosaix.event_monitor import publish_display, verified_display

MIN_SEARCH_CUT = 15.
DEFAULT_SEARCH_CUT = 10000.
PREFERRED_SEED_MM = 3.
_BUSY = (errno.ENOTEMPTY, errno.EBUSY)


def _write(path, value):
    tmp = path.with_suffix(".tmp")
    with tmp.open("x") as out:
        json.dump(value, out, allow_nan=False, separators=(",", ":"))
    tmp.replace(path)


def _positions(geometry):
    model = Geometry(geometry, pose="corrected")
    return [list(model.layer_pose(i).translation) +
            geometry["updates"][0].get(str(i), {}).get("rotation_vector_rad", [0.]*3)
            for i in range(model.layer_count)]


def _bytes(root):
    total = 0
    for directory, _, names in os.walk(root):
        for name in names:
            try:
                total += (Path(directory)/name).stat().st_size
            except FileNotFoundError:
                pass  # Another worker has just removed its own trial.
    return total


def _remove_trial(path):
    """A shared volume may briefly retain a just-deleted Pede subdirectory."""
    for attempt in range(5):
        try:
            shutil.rmtree(path)
            return
        except OSError as error:
            if error.errno not in _BUSY or attempt == 4:
                raise
            time.sleep(.05 * 2**attempt)


def _failure_logs(temp, destination):
    with destination.open("xb") as out:
        for path in temp.rglob("*.log"):
            if path.is_file() and not path.is_symlink():
                out.write((str(path.relative_to(temp))+"\n").encode())
                with path.open("rb") as log:
                    log.seek(max(0, path.stat().st_size-16384))
                    out.write(log.read())


def best_candidate(history, *, legacy=False):
    """Keep only a remeasured improvement, never the next untested proposal."""
    if not history or not history[0]["tracks"]:
        return None
    baseline = history[0]
    best = None
    for previous, step in zip(history, history[1:]):
        if (previous["status"] != "update" or step["tracks"] < baseline["tracks"]
                or step["tracks"] < .8 * previous["tracks"]
                or (legacy and step["chi2_ndf"] >= baseline["chi2_ndf"])
                or step["residual_um"] >= (best or baseline)["residual_um"]):
            continue
        best = step
    return best


def _compare(selected, final):
    if any(selected[k] != final[k] for k in ("events", "resolved", "tracks", "accepted_digest")):
        raise ValueError("Final ACTS replay did not reproduce the selected iteration")


class Coordinator:
    def __init__(self, run, output, *, tracks=None, jobs=2, iterations=12,
                 search_cut=None, seed_mm=None, policy=None, nominal=None,
                 build=REPO/"build/step1", debug=False):
        self.run = Path(run).resolve()
        self.root = Path(output).resolve()/"set_alignment"
        manifest = read(self.run/"manifest.json")
        self.rid = manifest["run_id"]
        config = manifest["config"]
        self.number = config["run_number"]
        tracking = config.get("tracking", {})
        alignment = config.get("alignment", {})
        if tracks is None:
            tracks = alignment.get("accepted_tracks_per_batch", 100)
        if search_cut is None:
            search_cut = tracking.get("chi2_cut_off", DEFAULT_SEARCH_CUT)
        # Preserve legacy runs without a recorded unfolder. Otherwise use the
        # same native defaults as acquisition when optional seed widths are absent.
        unfolder = config.get("unfolder", dict(max_residual=5., preferred_seed_residual_mm=PREFERRED_SEED_MM))
        if seed_mm is None:
            seed_mm = unfolder.get("max_residual", 1.)
        preferred_mm = unfolder.get("preferred_seed_residual_mm", 0.)
        self.acquisition = config
        if debug and config.get("monitoring", {}).get("compact_diagnostics"):
            self.acquisition = dict(config, monitoring=dict(config["monitoring"], compact_diagnostics=False))
        self.mask = self.run/"pixel_mask.json"
        for name in ("geometry.json", "pixel_mask.json"):
            if digest(self.run/name) != manifest["sha256"][name]:
                raise ValueError(f"Source changed: {name}")
        if not (1 <= jobs <= 32 and 1 <= iterations <= 1000 and tracks > 0
                and 0 < search_cut < math.inf and 0 <= preferred_mm < seed_mm < math.inf):
            raise ValueError("Invalid set, iteration, search radius or CKF limits")
        original = read(self.run/"geometry.json")
        self.start = read(nominal) if nominal else original
        if len(self.start["layer_x_mm"]) != len(original["layer_x_mm"]):
            raise ValueError("Nominal geometry changed the number of MOSAIX layers")
        readout_mask, _, model = set_replay.alignment_layout(config, len(self.start["layer_x_mm"]))
        self.targets = model["target_layers"]
        if manifest.get("expected_active_layer_mask", readout_mask) != readout_mask:
            raise ValueError("Set replay readout mask differs from acquisition")
        if not self.start.get("updates") or (not nominal and config.get("geometry", {}).get("pose") == "nominal"):
            self.start["updates"] = [{}]
        _positions(self.start)
        self.build = Path(build).resolve()
        self.jobs, self.debug = jobs, debug
        self.settings = dict(tracks=tracks, iterations=iterations,
                             search_cut=search_cut, preferred_mm=preferred_mm, seed_mm=seed_mm,
                             policy=set_fit.validate_policy(policy))
        self.lock = threading.RLock()
        self.v0 = "v0-"+set_replay.geometry_hash(self.start)
        self.latest = (-1, self.v0, self.start)
        self.display = dict(run_id=self.rid, cutoff=search_cut, events=[], planes={})
        self.progress = dict(schema="mosaix-set-alignment-v1", run_id=self.rid, run_number=self.number,
                             layer_count=len(self.start["layer_x_mm"]),
                             state="RUNNING", track_limit=tracks, chi2_diagnostic_only=True,
                             sets=[], peak_scratch_bytes=0)
        self.root.mkdir(parents=True)
        self.scratch = self.root/("debug" if debug else ".scratch")
        self.scratch.mkdir()
        shutil.copyfile(self.mask, self.root/"pixel_mask.json")
        self.mask = self.root/"pixel_mask.json"
        if digest(self.mask) != manifest["sha256"]["pixel_mask.json"]:
            raise ValueError("Changed mask")
        _write(self.root/"initial.json", dict(geometry=self.start, calibration_id=self.latest[1],
                                              mask_sha256=digest(self.mask), settings=self.settings))
        self.report()

    def report(self, row=None, **values):
        with self.lock:
            (self.progress if row is None else row).update(values)
            size = _bytes(self.scratch)
            self.progress.update(scratch_bytes=size, peak_scratch_bytes=max(
                size, self.progress["peak_scratch_bytes"]))
            _write(self.root/"progress.json", self.progress)

    def _cleanup(self, path):
        """Retry stale shared-volume entries at the enclosing directory boundary."""
        if self.debug:
            return
        if not path.is_relative_to(self.scratch) or path.resolve() != path:
            raise ValueError(f"Refusing cleanup outside the private scratch tree: {path}")
        try:
            _remove_trial(path)
        except OSError as error:
            if error.errno not in _BUSY:
                raise
            # Each set owns its trial directories. The last retry covers the
            # entire private scratch tree only after all workers have exited.
            if path == self.scratch:
                self.report(cleanup_warning=str(error))
            print(f"Warning: scratch cleanup deferred for {path}: {error}", file=sys.stderr, flush=True)

    def write_backlog(self, snapshot):
        # Do not rescan scratch or rewrite the full iteration history on every heartbeat.
        _write(self.root/"backlog.json", snapshot)

    def check_published(self, row):
        """The final replay has verified PODIO. Check the published files before unlink."""
        folder = self.root/f"set-{row['set_id']:06d}"
        receipt = read(folder/"calibration.json")
        if (receipt["run_id"] != self.rid or receipt["run_number"] != self.number
                or any(receipt[k] != row[k] for k in (
                    "set_id", "first_tf", "last_tf", "byte_start", "byte_end", "wire_sha256",
                    "calibration_id", "status", "accepted_digest", "tracks", "events", "resolved"))
                or receipt["geometry_hash"] != set_replay.geometry_hash(receipt["geometry"])
                or receipt["mask_sha256"] != digest(self.mask)
                or receipt["root_sha256"] != digest(folder/"reconstructed.root")):
            raise ValueError(f"Unverified set output, keeping MXTF for {folder.name}")

    def process(self, *, finished=lambda: True, first_only=False, release_wire=False):
        if release_wire and (self.debug or first_only or self.root.parent != self.run
                             or not self.acquisition.get("wire_segment_tfs")):
            raise ValueError("MXTF reclamation requires a fresh complete in-place capture")
        backlog = Backlog(self, reclaim=release_wire)
        try:
            backlog.run(intervals, finished, first_only)
            self._cleanup(self.scratch)
            backlog.publish("COMPLETED")
            self.report(state="COMPLETED")
            return self.progress
        except Exception as error:
            self.report(state="FAILED", reason=str(error))
            try:
                backlog.running.clear()  # pool shutdown has joined every in-flight job
                backlog.publish("FAILED")
            except Exception as secondary:
                print("Could not save failed backlog:", secondary, file=sys.stderr)
            raise

    def worker(self, row):
        # Capture once at job start, not at first hit, not on every iteration.
        with self.lock:
            end, initial_id, initial = self.latest
            if end >= row["first_tf"]:
                # An earlier job might be descheduled before its first lock.
                initial_id, initial = self.v0, self.start
                for prev in reversed(self.progress["sets"][:row["set_id"]]):
                    if prev["status"] == "STABLE" and prev["last_tf"] < row["first_tf"]:
                        stored = self.root/f"set-{prev['set_id']:06d}"/"calibration.json"
                        initial_id, initial = prev["calibration_id"], read(stored)["geometry"]
                        break
            self.report(row, initial_id=initial_id, status="ITERATING", positions=_positions(initial))
        name = f"set-{row['set_id']:06d}"
        temp = self.scratch/name
        temp.mkdir()
        try:
            stream = temp/"wire.jsonl"
            extract(self.run, row, stream)
            common = dict(run_id=self.rid, run_number=self.number, set_id=row["set_id"], acquisition=self.acquisition,
                          first_tf=row["first_tf"], count=row["last_tf"]-row["first_tf"]+1,
                          initial_id=initial_id, seed_mm=self.settings["seed_mm"], build=self.build,
                          cut=self.settings["search_cut"], preferred_mm=self.settings["preferred_mm"])
            geometry, status, reason, selected, fit = self.iterate(row, temp, initial, stream, common)
            iteration = selected["iteration"] if selected else 0
            gh = set_replay.geometry_hash(geometry)
            if selected and selected["geometry_hash"] != gh:
                raise ValueError("Selected trial geometry changed")
            cid = f"{self.rid}-{name}-{gh}"
            final = temp/"final"
            final.mkdir()
            stats = set_replay.replay(final, stream, geometry, self.mask, **common,
                                      iteration=iteration, calibration_id=cid,
                                      status=status, final=True)
            if selected is not None:
                _compare(selected, stats)
            display = None
            if (final/'display-offsets.json').is_file():
                display = verified_display(final, geometry, read(final/'set.json'), compact=True)
            root = final/"reconstructed.root"
            if not root.stat().st_size or digest(stream) != row["wire_sha256"]:
                raise ValueError("Missing ROOT output or changed input")
            record = dict(row, status=status, reason=reason, calibration_id=cid,
                          positions=_positions(geometry), tracks=stats["tracks"],
                          events=stats["events"], resolved=stats["resolved"],
                          accepted_digest=stats["accepted_digest"])
            if status == "STABLE":
                histograms = stats.pop("stable_residuals", None)
                if not valid_residuals(histograms, len(geometry["layer_x_mm"])):
                    raise ValueError("Missing or invalid final residual histograms")
                record["stable_residuals"] = histograms
            if status == "GEOMETRY_CONVERGED" or (status == "NOT_CONVERGED" and iteration > 0):
                record["candidate_iteration"] = iteration
            ready = temp/"ready"
            ready.mkdir()
            root.rename(ready/root.name)
            # Keep full CKF history addressable even when the trial directory is removed.
            details = final/"tracks.jsonl.attempts.zlib"
            if details.exists():
                for path in (final/"tracks.jsonl", details):
                    path.rename(ready/path.name)
            receipt = dict(record, run_id=self.rid, run_number=self.number, geometry=geometry,
                           geometry_hash=gh, mask_sha256=digest(self.mask), final=stats,
                           root_sha256=digest(ready/root.name), fit=fit)
            _write(ready/"calibration.json", receipt)
            if read(ready/"calibration.json")["geometry_hash"] != gh:
                raise ValueError("Calibration readback mismatch")
            self.report()
            ready.rename(self.root/name)
            self._cleanup(temp)
            with self.lock:
                if status == "STABLE" and row["last_tf"] > self.latest[0]:
                    self.latest = (row["last_tf"], cid, geometry)
                self.report(row, **record)
                if display is not None:
                    self.display = publish_display(self.root/'events.json', self.display, display)
            print(name, status, reason, flush=True)
        except Exception as error:
            self.report(row, status="FAILED", reason=str(error))
            if not self.debug and temp.is_dir() and not temp.is_symlink() and not (self.root/name).exists():
                # A secondary error saving logs or reclaiming space must not
                # overwrite the reason the ACTS replay or fit actually failed.
                try:
                    _failure_logs(temp, self.root/(name+".log"))
                    self._cleanup(temp)
                except (OSError, ValueError) as secondary:
                    self.report(row, cleanup_warning=str(secondary))
            raise

    def iterate(self, row, temp, initial, stream, common):
        if row["close_reason"] == "end":
            return initial, "INCOMPLETE", "End of input before limit", None, None
        stage, geometry, previous_tracks = set_fit.FOUR_AXIS, initial, None
        # Only small pose records are retained in memory, never trial ROOT files.
        poses = []
        highest_update = -1
        reason = "Iteration limit reached"
        for i in range(self.settings["iterations"]):
            trial = temp/f"iteration-{i}"
            trial.mkdir()
            stats = set_replay.replay(trial, stream, geometry, self.mask, **common, iteration=i)
            fit = set_fit.fit_set(trial, set_replay.layer_x_mm(geometry), self.build,
                                  stage=stage, policy=self.settings["policy"])
            if fit["tracks"] != stats["tracks"]:
                raise ValueError("ACTS and Mille track counts differ")
            if previous_tracks is not None and stats["tracks"] < .8*previous_tracks:
                fit.update(status="rejected", reason="More than 20% of selected tracks lost",
                           delta=[[0.]*6 for _ in geometry["layer_x_mm"]])
            if fit["status"] == "stable" and fit["stage"] < highest_update:
                fit.update(status="rejected", reason="Previously fitted axes no longer observable")
            poses.append(geometry)
            step = dict(stats, iteration=i, cut=common["cut"], geometry_hash=set_replay.geometry_hash(geometry),
                        proposal=fit.get("proposal"), **{k:fit[k] for k in (
                            "stage", "reason", "status", "metrics", "delta", "errors", "trials")})
            phase = "GEOMETRY_CONVERGED" if fit["status"] in ("stable", "geometry_converged") else "ITERATING"
            self.report(row, status=phase, history=row["history"]+[step], tracks=stats["tracks"],
                        positions=_positions(geometry), reason=fit["reason"])
            self._cleanup(trial)
            if fit["status"] == "stable":
                return geometry, "STABLE", fit["reason"], step, fit
            if fit["status"] == "geometry_converged":
                return geometry, "GEOMETRY_CONVERGED", fit["reason"], step, fit
            if fit["status"] != "update":
                reason = fit["reason"]
                break
            previous_tracks = stats["tracks"]
            highest_update = max(highest_update, fit["stage"])
            try:
                geometry = set_replay.compose(geometry, fit["delta"], target_layers=self.targets)
            except ValueError as error:
                reason = f"Invalid proposed geometry: {error}"
                break
            stage = fit["next_stage"]
        best = best_candidate(row["history"])
        if best:
            i = best["iteration"]
            return poses[i], "NOT_CONVERGED", reason+f"; saved provisional v{i} for this set only", best, None
        # Rollback replays iteration 0. Verify it like any selected step,
        # without advertising the initial geometry as a provisional update.
        return initial, "NOT_CONVERGED", reason+"; retained initial calibration", row["history"][0], None


def source_closed(run):
    """Require the controller's verified end when following a newly opened run."""
    path = run/"verification.json"
    if not path.is_file():
        return False
    report = read(path)
    if not report["passed"] or report["run_id"] != run.name:
        raise ValueError("Acquisition verification failed")
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--follow", action="store_true")
    parser.add_argument("--release-wire", action="store_true", help="Reclaim verified live MXTF segments")
    parser.add_argument("--first-set", action="store_true")
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--tracks", type=int)
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--iterations", type=int, default=12)
    parser.add_argument("--search-cut", type=float)
    parser.add_argument("--seed-mm", type=float)
    parser.add_argument("--policy", type=Path)
    parser.add_argument("--nominal", type=Path)
    opts = vars(parser.parse_args())
    follow, first = opts.pop("follow"), opts.pop("first_set")
    run = opts["run"]
    release = opts.pop("release_wire")
    if follow and not read(run/"manifest.json")["config"].get("wire_segment_tfs"):
        parser.error("Live Track Sets require the EICrecon segmented MXTF journal")
    if release and not follow:
        parser.error("--release-wire requires --follow")
    if opts["policy"]:
        opts["policy"] = read(opts["policy"])
    if not follow and read(run/"termination.json")["exit_code"] != 0:
        raise ValueError("Source run did not terminate cleanly")
    Coordinator(**opts).process(finished=lambda: not follow or source_closed(run), first_only=first,
                                release_wire=release)


if __name__ == "__main__":
    main()

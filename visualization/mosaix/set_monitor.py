"""Read the compact track-set summaries and export an offline alignment report.

python3 -B -m visualization.mosaix.set_monitor RUN_DIRECTORY OUTPUT.html
"""
import argparse
from copy import deepcopy
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import sys
import threading
from typing import NamedTuple, Optional

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from calibration.reconstruction.set_residuals import valid_residuals
from geometry.transforms import multiply, rotation_exp, rotation_log

HERE = Path(__file__).resolve().parent
SCHEMA = "mosaix-set-alignment-v1"


def _fields(record, *, layer_count=6, text=(), counts=(), metrics=(), arrays=()):
    """Only allow public scalar fields and one row of six parameters per physical layer."""
    if not isinstance(record, dict):
        raise ValueError("Invalid set alignment record")
    result = {}
    for key in (*text, *counts, *metrics, *arrays):
        value = record.get(key)
        if value is None:
            continue
        if key in text:
            valid = isinstance(value, str)
        elif key in counts:
            valid = type(value) is int and value >= 0
        elif key in metrics:
            valid = type(value) in (int, float) and math.isfinite(value)
        else:
            valid = (isinstance(value, list) and len(value) == layer_count
                     and all(isinstance(row, list) and len(row) == 6
                             and all(v is None or type(v) in (int, float) and math.isfinite(v)
                                     for v in row) for row in value))
        if not valid:
            raise ValueError(f"Invalid set alignment {key}")
        result[key] = value
    return result


def _step(record, layer_count=6):
    # ACTS metrics belong to the accepted tracks. The nested Pede metrics use a different NDF.
    step = _fields(record, layer_count=layer_count, text=("status", "reason"),
                   counts=("iteration", "stage", "tracks", "resolved", "acts_ndf_sum"),
                   metrics=("cut", "mean_chi2", "chi2_ndf"), arrays=("delta", "errors", "proposal"))
    # Older UPDATE records stored the actual motion and common damping only.
    # Rejected or converged steps have zero motion, not a zero proposal.
    damping = record.get("metrics", {}).get("damping")
    if (step.get("status") == "update" and "proposal" not in step
            and "delta" in step and "errors" in step
            and type(damping) in (int, float) and 0 < damping <= 1):
        step["proposal"] = [[v / damping if v is not None and err is not None else None
                             for v, err in zip(row, errors)]
                            for row, errors in zip(step["delta"], step["errors"])]
    values = record.get("layer_chi2")
    if values is not None:
        if not (isinstance(values, list) and len(values) == layer_count and all(
                v is None or type(v) in (int, float) and math.isfinite(v) for v in values)):
            raise ValueError("Invalid layer chi-square")
        step["layer_chi2"] = values
    if "common_tfs" in record.get("metrics", {}):
        step["quality"] = _fields(record["metrics"], text=("pede_status", "warning"),
                                  counts=("parent_tfs", "common_tfs", "rank", "downweighted_tracks",
                                          "mille_ndf_sum"),
                                  metrics=("sigma_scale", "cv_gain", "cv_gain_se", "chi2_ndf",
                                           "cv_rms_gain_um", "cv_rms_se_um"))
        bounded = record["metrics"].get("geometry_converged")
        if isinstance(bounded, bool):
            step["quality"]["geometry_converged"] = bounded
    if "decisions" in record:
        step["decisions"] = _fields(record["decisions"], counts=(
            "measurementCount", "duplicateLayer", "missingEndpoint", "outlier",
            "invalidState", "nonFiniteDerivative"))
    return step


def _offset(previous, increment):
    """Global motion of each sensor plane about its mean tile centre, as in set_replay.compose."""
    result = []
    for pose, change in zip(previous, increment):
        values = [v if v is not None else 0. for v in change]
        shift = [pose[i] + values[i] for i in range(3)]
        rotation = multiply(rotation_exp(values[3:]), rotation_exp(pose[3:]))
        result.append(shift + list(rotation_log(rotation)))
    return result


def _proposals(row, offset):
    """Only a complete applied history can seed a later set."""
    if offset is None:
        return None
    for index, step in enumerate(row["history"]):
        if step.get("iteration") != index:
            break
        if "proposal" in step:
            target = _offset(offset, step["proposal"])
            step["run_proposal"] = [
                [None if v is None else value for v, value in zip(change, pose)]
                for change, pose in zip(step["proposal"], target)]
        if step.get("status") == "update" and "delta" in step:
            offset = _offset(offset, step["delta"])
        elif (step.get("status") == "stable" and index == len(row["history"]) - 1
              and row.get("status") == "STABLE" and row.get("calibration_id")):
            return offset
        else:
            break
    return None


def _merge(total, incoming):
    for axis in ("x", "y"):
        for dest, source in zip(total[axis], incoming[axis]):
            for key in ("count", "sum", "sum_squares"):
                dest[key] += source[key]
            for index, count in enumerate(source["bins"]):
                dest["bins"][index] += count


class _CachedSet(NamedTuple):
    token: bytes
    start: Optional[list]
    row: dict
    end: Optional[list]
    ready: bool


class _SetCache:
    """One generation per live run. Never modify a previously returned feed."""

    def __init__(self):
        self.lock = threading.Lock()
        self.rows = {}
        self.keys = ()
        self.total = None
        self.revision = None

    def summarize(self, items, compact, layer_count=6):
        rows, stable, verified = {}, {}, []
        if any(not isinstance(item, dict) or type(item.get("set_id")) is not int for item in items):
            raise ValueError("Invalid track set")
        for item in sorted(items, key=lambda row: row["set_id"]):
            sid = item["set_id"]
            if sid < 0 or sid in rows or not isinstance(item.get("history", []), list):
                raise ValueError("Invalid track set or iteration list")
            source = item.get("initial_id") or ""
            if not isinstance(source, str):
                raise ValueError("Invalid initial calibration")
            start = [[0.] * 6 for _ in range(layer_count)] if source.startswith("v0-") else stable.get(source)
            # The producer replaces progress.json atomically. Cache only the
            # last version of each row, including the actual parent pose. A
            # late or corrected parent must invalidate inherited proposals.
            token = b""
            if compact:
                token = hashlib.sha256(json.dumps(item, separators=(",", ":")).encode()).digest()
            cached = self.rows.get(sid)
            residuals = item.get("stable_residuals")
            if cached and cached.token == token and cached.start == start:
                _, _, row, end, ready = cached
            else:
                row = _fields(item, layer_count=layer_count, text=("initial_id", "calibration_id", "status", "reason", "close_reason"),
                              counts=("set_id", "first_tf", "last_tf", "selected", "tracks", "candidate_iteration"),
                              arrays=("positions",))
                row["history"] = [_step(step, layer_count) for step in item.get("history", [])]
                end = _proposals(row, start)
                ready = (row.get("status") == "STABLE" and bool(row.get("calibration_id", "").strip())
                         and valid_residuals(residuals, layer_count=layer_count))
                if ready and not compact:
                    row["stable_residuals"] = residuals
            if end is not None:
                stable[row["calibration_id"]] = end
            rows[sid] = _CachedSet(token, start, row, end, ready)
            if ready and compact:
                verified.append((token, residuals))

        result = {"sets": [entry.row for entry in rows.values()]}
        keys = tuple(token for token, _ in verified)
        if keys != self.keys:
            # Normal appends cost 12 x 402 bins per new STABLE set. Rebuild
            # in set order on correction, removal or out-of-order completion.
            total, first = None, 0
            if keys[:len(self.keys)] == self.keys:
                total, first = deepcopy(self.total), len(self.keys)
            for _, histograms in verified[first:]:
                if total is None:
                    total = deepcopy(histograms)
                else:
                    _merge(total, histograms)
            self.keys, self.total = keys, total
            self.revision = hashlib.sha256(json.dumps(total, separators=(",", ":")).encode()).hexdigest()
        if self.total:
            result["residual_summary"] = dict(ready=len(keys), histograms=self.total, revision=self.revision)
        self.rows = rows
        return result


@lru_cache(maxsize=4)
def _cache(path, run_id, number, layer_count=6):
    return _SetCache()


def _backlog(run):
    """Only the coordinator's bounded summary is public, never the input journals."""
    path = Path(run) / "set_alignment" / "backlog.json"
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("Unexpected backlog link")
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_size > 256 * 1024:
        raise ValueError("Invalid backlog summary")
    data = json.loads(path.read_bytes())
    counters = ("queued_sets", "active_sets", "pending_tf", "buffered_bytes")
    result = _fields(data, text=("run_id", "state", "retention"),
                     counts=(*counters, "jobs", "completed_sets", "forming_tracks", "target_tracks",
                             "acquired_tf", "finalized_tf", "contiguous_tf", "released_bytes", "free_bytes",
                             "peak_queued_sets", "peak_buffered_bytes"),
                     metrics=("oldest_wait_s", "oldest_unfinished_s", "elapsed_s"))
    history = data.get("history", [])
    if (not result.get("run_id") or not isinstance(history, list)
            or result.get("retention") not in ("segmented", "retained")):
        raise ValueError("Invalid backlog identity or retention")
    result["history"] = [_fields(item, counts=counters, metrics=("elapsed_s",))
                         for item in history[-180:]]
    return result


def backlog_monitor(runs):
    """A new queue sample must not invalidate the cache of fits and residuals."""
    summaries = [doc for run in dict.fromkeys(runs) if (doc := _backlog(run)) is not None]
    return {"enabled": bool(summaries), "runs": summaries}


def _progress(run, compact):
    path = Path(run) / "set_alignment" / "progress.json"
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("Expected regular alignment summary")
    if not path.exists():
        return None
    if not path.is_file():
        raise ValueError("Missing regular alignment summary")
    data = json.loads(path.read_bytes())
    doc = _fields(data, text=("schema", "run_id", "state", "reason"),
                  counts=("run_number", "scratch_bytes", "peak_scratch_bytes", "track_limit"))
    if (doc.get("schema") != SCHEMA or not doc.get("run_id")
            or not isinstance(data.get("sets"), list)):
        raise ValueError("Invalid set alignment summary")
    if "chi2_diagnostic_only" in data:
        if not isinstance(data["chi2_diagnostic_only"], bool):
            raise ValueError("Invalid alignment chi-square policy")
        doc["chi2_diagnostic_only"] = data["chi2_diagnostic_only"]
    layer_count = data.get("layer_count", 6)
    if type(layer_count) is not int or not 4 <= layer_count <= 7:
        raise ValueError("Invalid alignment layer count")
    if layer_count != 6:
        doc["layer_count"] = layer_count
    cache = _cache(path, doc["run_id"], doc.get("run_number"), layer_count) if compact else _SetCache()
    with cache.lock:
        doc.update(cache.summarize(data["sets"], compact, layer_count))
    if not compact:
        # The dashboard archive and standalone HTML have no live sampler.
        backlog = _backlog(run)
        if backlog is not None:
            if backlog["run_id"] != doc["run_id"]:
                raise ValueError("Backlog run differs from track sets")
            doc["backlog"] = backlog
    return doc


def set_monitor(runs, *, compact=False):
    """Load the sidecar independently of ROOT snapshots and legacy fit results."""
    summaries = [doc for run in dict.fromkeys(runs) if (doc := _progress(run, compact)) is not None]
    return {"enabled": bool(summaries), "runs": summaries}


def export_set_report(run, path):
    """Save just the track-set panel with its data. No JSROOT, server or replay required."""
    feed = set_monitor([run])
    if not feed["enabled"]:
        raise ValueError("Missing set_alignment/progress.json")
    payload = json.dumps(feed, allow_nan=False, separators=(",", ":")).replace("<", r"\u003c")
    script = (HERE / "set_alignment.js").read_text(encoding="utf-8")
    styles = (HERE / "set_alignment.css").read_text(encoding="utf-8")
    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>MOSAIX · Track set alignment</title>
<style>{styles}</style></head>
<body class="set-report"><main><h1>MOSAIX · Track set alignment</h1>
<section id="set-alignment" aria-label="Track set alignment"></section>
<noscript>Enable JavaScript to inspect the saved alignment summary.</noscript></main>
<script type="application/json" id="set-summary">{payload}</script>
<script>{script}</script></body></html>
"""
    with Path(path).open("x", encoding="utf-8") as stream:
        stream.write(page)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    export_set_report(args.run, args.output)

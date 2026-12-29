"""Read the compact track-set summaries and export an offline alignment report.

python3 -B -m visualization.mosaix.set_monitor RUN_DIRECTORY OUTPUT.html
"""
import argparse
import json
import math
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from calibration.reconstruction.set_residuals import valid_residuals
from geometry.transforms import multiply, rotation_exp, rotation_log

HERE = Path(__file__).resolve().parent
SCHEMA = "mosaix-set-alignment-v1"


def _fields(record, *, text=(), counts=(), metrics=(), arrays=()):
    """Only allow public scalar fields and the six layer × six parameter matrices."""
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
            valid = (isinstance(value, list) and len(value) == 6
                     and all(isinstance(row, list) and len(row) == 6
                             and all(v is None or type(v) in (int, float) and math.isfinite(v)
                                     for v in row) for row in value))
        if not valid:
            raise ValueError(f"Invalid set alignment {key}")
        result[key] = value
    return result


def _step(record):
    # ACTS metrics belong to the accepted tracks. The nested Pede metrics use a different NDF.
    step = _fields(record, text=("status", "reason"),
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
        if not (isinstance(values, list) and len(values) == 6 and all(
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


def _run_proposals(sets):
    """Follow actual calibration ancestry. Only applied steps can change the next starting pose."""
    stable = {}
    for row in sets:
        source = row.get("initial_id", "")
        offset = [[0.] * 6 for _ in range(6)] if source.startswith("v0-") else stable.get(source)
        if offset is None:
            continue
        for index, step in enumerate(row["history"]):
            # An incomplete history cannot establish a displacement from the run origin.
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
                stable[row["calibration_id"]] = offset
            else:
                break


def _progress(run):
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
    doc["sets"] = []
    seen = set()
    for item in data["sets"]:
        row = _fields(item, text=("initial_id", "calibration_id", "status", "reason", "close_reason"),
                      counts=("set_id", "first_tf", "last_tf", "selected", "tracks", "candidate_iteration"),
                      arrays=("positions",))
        if ("set_id" not in row or row["set_id"] in seen or
                not isinstance(item.get("history", []), list)):
            raise ValueError("Invalid track set or iteration list")
        seen.add(row["set_id"])
        row["history"] = [_step(step) for step in item.get("history", [])]
        residuals = item.get("stable_residuals")
        if (row.get("status") == "STABLE" and row.get("calibration_id", "").strip()
                and valid_residuals(residuals)):
            row["stable_residuals"] = residuals
        doc["sets"].append(row)
    doc["sets"].sort(key=lambda item: item["set_id"])
    _run_proposals(doc["sets"])
    return doc


def set_monitor(runs):
    """Load the sidecar independently of ROOT snapshots and legacy fit results."""
    summaries = [doc for run in dict.fromkeys(runs) if (doc := _progress(run)) is not None]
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

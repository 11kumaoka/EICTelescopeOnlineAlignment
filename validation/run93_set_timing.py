"""Measure alignment set spans in acquisition time on a verified MOSAIX replay.

Each timestamp is the start of a parent TF, relative to the builder origin.
A single-TF set therefore has span zero. Gap is the next set's first TF
start minus the preceding set's last TF start and can be negative.
No processing timestamps or assumed fixed TF lengths are used.
"""
import argparse
import json
from math import isfinite
from pathlib import Path
import re


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _uint(row, key):
    value = row[key]
    _require(type(value) is int and value >= 0, f"Invalid {key}")
    return value


def _bounds(values):
    return dict(min=min(values), max=max(values)) if values else None


def summarize(run):
    """Return JSON-compatible timing diagnostics. Does not alter fits or decisions."""
    try:
        return _summarize(Path(run))
    except (KeyError, TypeError, OverflowError) as exc:
        raise ValueError(f"Invalid track set timing input: {exc}") from exc


def _summarize(run):
    manifest = json.loads((run/"manifest.json").read_bytes())
    verify = json.loads((run/"verification.json").read_bytes())
    builder = json.loads((run/"builder/summary.json").read_bytes())
    number = _uint(manifest["config"], "run_number")
    alignment = manifest["config"]["alignment"]
    size = _uint(alignment, "accepted_tracks_per_batch")
    limit = alignment.get("max_set_seconds")
    period = _uint(builder, "integration_window_ps")
    _require(verify["passed"] is True and manifest["run_id"] == verify["run_id"] == run.name,
             "Need a verified run with matching identity")
    _require(size > 0 and period > 0, "Invalid track set size or window duration")

    def seconds(windows):
        return windows * period / 10**12

    if limit is not None:
        _require(type(limit) in (float, int) and isfinite(limit) and limit > 0
                 and seconds(round(limit * 10**12 / period)) == limit, "Invalid max_set_seconds")

    offsets = {}
    with (run/"builder/acquisition.jsonl").open() as stream:
        for line in stream:
            row = json.loads(line)
            tf, offset = _uint(row, "timeframe_id"), _uint(row, "offset")
            _require(line.endswith("\n") and row["run_id"] == run.name and _uint(row, "run_number") == number
                     and tf not in offsets, "Incomplete, foreign or duplicate acquisition record")
            offsets[tf] = offset
    _require(len(offsets) == _uint(verify, "timeframes") == _uint(builder, "frames"),
             "Incomplete acquisition log")
    ordered = [offsets[tf] for tf in sorted(offsets)]
    _require(all(a <= b for a, b in zip(ordered, ordered[1:])), "Acquisition offsets regressed")

    receipts = []
    for path in (run/"mille").glob("v*-batch-*.json"):
        match = re.fullmatch(r"v(\d+)-batch-(\d+)\.(complete|incomplete)\.json", path.name)
        _require(match, f"Unexpected receipt name {path.name}")
        receipts.append((int(match[1]), int(match[2]), match[3] == "complete", path))

    sets, spans, pairs = [], [], []
    prior_tfs = set()
    partial_tracks = 0
    for version, index, complete, path in sorted(receipts):
        doc = json.loads(path.read_bytes())
        events = doc["events"]
        # A timer may seal an eligible set below the configured track limit.
        batch_size = _uint(doc, "batch_size")
        _require(doc["run_id"] == run.name and _uint(doc, "run_number") == number
                 and _uint(doc, "version") == version and _uint(doc, "batch_sequence") == index
                 and 0 < batch_size <= size and doc["pede_eligible"] is complete
                 and isinstance(events, list) and 0 < len(events) == _uint(doc, "accepted_tracks") <= batch_size
                 and (not complete or len(events) == batch_size), f"Inconsistent receipt {path.name}")
        tfs, sequences = set(), []
        for event in events:
            tf = _uint(event, "tf_id")
            _require(tf in offsets and _uint(event, "version") == version
                     and _uint(event, "run_number") == number, f"Unmatched event in {path.name}")
            tfs.add(tf)
            sequences.append(_uint(event, "input_sequence"))
        # Completion order can differ from acquisition order with several workers.
        lo, hi = offsets[min(tfs)], offsets[max(tfs)]
        span = seconds(hi - lo)
        previous = None
        if sets and sets[-1]["version"] == version:
            last = sets[-1]
            _require(index == last["batch_sequence"] + 1, "Invalid set sequence")
            start = min(lo, offsets[last["first_tf"]])
            end = max(hi, offsets[last["last_tf"]])
            previous = dict(shared_tfs=len(prior_tfs & tfs),
                            gap_s=seconds(lo - offsets[last["last_tf"]]),
                            combined_span_s=seconds(end - start),
                            ordered_disjoint=(last["last_tf"] < min(tfs) and
                                              last["last_sequence"] < min(sequences)))
            if complete and last["complete"]:
                pairs.append(previous["combined_span_s"])
        else:
            _require(index == 0, "Missing first set in geometry version")
        if complete:
            spans.append(span)
        else:
            partial_tracks += len(events)
        sets.append(dict(version=version, batch_sequence=index, complete=complete, tracks=len(events),
                         batch_size=batch_size, unique_tfs=len(tfs), first_tf=min(tfs), last_tf=max(tfs),
                         first_sequence=min(sequences), last_sequence=max(sequences),
                         first_s=seconds(lo), last_s=seconds(hi), span_s=span, previous=previous))
        if limit is not None:
            reason = "count" if len(events) == size else "time"
            if not complete:
                reason = "end"
            _require(_uint(doc, "track_limit") == size and seconds(_uint(doc, "max_set_windows")) == limit
                     and _uint(doc, "first_window") == lo and _uint(doc, "last_window") == hi
                     and span < limit and doc["close_reason"] == reason
                     and (complete or len(events) < batch_size == size),
                     f"Inconsistent timing for {path.name}")
            sets[-1]["close_reason"] = reason
        prior_tfs = tfs
    _require(len(spans) == _uint(verify, "complete_batches") and partial_tracks == _uint(verify, "partial_tracks")
             and sum(row["tracks"] for row in sets) == _uint(verify, "selected"), "Missing or extra track sets")
    result = dict(schema="mosaix-set-timing-v1", run_id=run.name, run_number=number,
                  time_basis="parent_tf_start", integration_window_ps=period, track_limit=size,
                  complete_span_s=_bounds(spans), adjacent_complete_span_s=_bounds(pairs), sets=sets)
    if limit is not None:
        result["max_set_seconds"] = limit
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="Verified run directory containing builder/ and mille/")
    try:
        print(json.dumps(summarize(parser.parse_args().run), indent=2, allow_nan=False))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))

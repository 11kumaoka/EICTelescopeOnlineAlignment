"""Compare two closed MOSAIX runs by the parent clusters actually used.

python3 -B -m validation.run93_diagnostics ORIGINAL CANDIDATE [--output FILE]
No input is modified. This compares reconstruction stability, not truth efficiency.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
import json
import math
from pathlib import Path

from visualization.mosaix.attempts import AttemptVerifier


def _records(path):
    with path.open(encoding="utf-8") as stream:
        for i, line in enumerate(stream, 1):
            if not line.endswith("\n"):
                raise ValueError(f"Unfinished journal entry {path}:{i}")
            yield json.loads(line)


def _key(row):
    return row["tfID"], row["eventID"]


def _joined(run):
    # Parallel workers can flush each journal in a different order.
    def detailed():
        path = run/"tracks.jsonl"
        with AttemptVerifier(path) as verifier:
            for row in _records(path):
                verifier.check(row, restore=True)
                yield row
    tracks = detailed()
    pending = {}
    for child in _records(run/"children.jsonl"):
        key = _key(child)
        while key not in pending:
            row = next(tracks, None)
            if row is None:
                raise ValueError(f"Missing track record for {key}")
            if _key(row) in pending:
                raise ValueError(f"Duplicate track key {_key(row)}")
            pending[_key(row)] = row
        yield child, pending.pop(key)
    if pending or next(tracks, None) is not None:
        raise ValueError("Unmatched track records")


def _elapsed(run):
    path = run/"state.json"
    if path.is_file():
        data = json.loads(path.read_text())
        if data.get("started_at") and data.get("ended_at"):
            start, end = (datetime.fromisoformat(data[k].replace("Z", "+00:00"))
                          for k in ("started_at", "ended_at"))
            return (end-start).total_seconds()
    return None


def _position_bin(mm):
    if mm < -5:
        return "<-5"
    if mm < 0:
        return "[-5,0)"
    return "[0,5)" if mm < 5 else ">=5"


class _Pulls:
    """Marginal local innovation / sigma, including failed branches and outliers."""
    def __init__(self):
        self.groups = defaultdict(lambda: defaultdict(lambda: [0, 0., 0., 0]))
        self.attempts = Counter()
        self.missing = 0

    def add(self, child, attempt, flips):
        direction = attempt["direction"]
        self.attempts[direction+"/"+attempt["status"]] += 1
        states = attempt.get("states", [])
        indices = [s.get("cluster") for s in states]
        points, sides, windows = [], [], []
        for index in indices:
            if index is None:
                continue
            if not 0 <= index < len(child["hits"]):
                raise ValueError("Invalid CKF cluster index")
            hit, rec = child["hits"][index], child["recHits"][index]
            points.append(rec["positionMM"])
            w = (hit.get("nominalWindow") or {}).get("relativeWindow")
            if w is not None:
                windows.append(w)
            if flips is not None and "cellID" in rec:
                tile = ((rec["cellID"] >> 23) & 15) - 1
                if 0 <= tile < 12:
                    sides.append((tile % 6 < 3) != (hit["layer"] in flips))
        crossing = "unknown"
        if len(set(sides)) > 1:
            crossing = "cross"
        elif len(sides) == len(states) and len(sides) >= 2:
            crossing = "same"
        slope = "unknown"
        if points:
            a, b = min(points), max(points)
            if b[0] > a[0]:
                mrad = 1000*math.hypot(b[1]-a[1], b[2]-a[2])/(b[0]-a[0])
                slope = "<20" if mrad < 20 else "20-50" if mrad < 50 else ">=50"
        span = str(max(windows)-min(windows)) if windows and len(windows)==len(states) else "unknown"
        for i, state in zip(indices, states):
            r, sigma = state.get("residualMM"), state.get("sigmaMM")
            if not r or not sigma or len(r)!=2 or len(sigma)!=2 or not all(
                    isinstance(x,(float,int)) and math.isfinite(x) for x in [*r,*sigma]) or min(sigma)<=0:
                self.missing += 1
                continue
            layer = pos_y = pos_z = window = "unknown"
            if i is not None:
                h = child["hits"][i]
                layer = "L"+str(h["layer"])
                window = str((h.get("nominalWindow") or {}).get("relativeWindow", "unknown"))
                pos_y, pos_z = map(_position_bin, child["recHits"][i]["positionMM"][1:])
            groups = dict(all="all", crossing=crossing, layer=layer, crossing_layer=crossing+"/"+layer,
                          global_y_mm=pos_y, global_z_mm=pos_z, status=attempt["status"],
                          slope_mrad=slope, window=window, window_span=span, direction=direction,
                          selection="outlier" if state["outlier"] else "used")
            for dim in (0,1):
                val = r[dim]/sigma[dim]
                for name, label in groups.items():
                    bins = self.groups[name][label+"/loc"+str(dim)]
                    bins[0] += 1
                    bins[1] += val
                    bins[2] += val*val
                    bins[3] += int(abs(val)>3)

    def report(self):
        return {name:{key:dict(n=n,mean=s/n,rms=math.sqrt(s2/n),
                               sd=math.sqrt(max(0,s2/n-(s/n)**2)),abs_gt_3=tail)
                      for key,(n,s,s2,tail) in rows.items()} for name,rows in self.groups.items()}


def _scan(run):
    geometry = run/"geometry.json"
    flips = set(json.loads(geometry.read_text()).get("flip_layers_x", [])) if geometry.is_file() else None
    versions, pulls, records = {}, _Pulls(), {}
    diagnostics = 0
    for child, row in _joined(run):
        k = (child["run"], *_key(child))
        if row.get("run",child["run"]) != child["run"]:
            raise ValueError(f"Run number mismatch {k}")
        if k in versions:
            raise ValueError(f"Duplicate event {k}")
        versions[k] = child["alignmentVersion"]
        if len(child["hits"]) != len(child["recHits"]) or row.get("measurements", len(child["hits"])) != len(child["hits"]):
            raise ValueError(f"Cluster count mismatch {k}")
        diag = row.get("trackingDiagnostics")
        if diag is not None:
            diagnostics += 1
            for attempt in diag["attempts"]:
                pulls.add(child, attempt, flips)
        decisions = row.get("alignmentDecisions", [])
        tracks = []
        for j,t in enumerate(row["resolvedTracks"]):
            ids = t["hitIndices"]
            if any(not 0 <= i < len(child["hits"]) for i in ids):
                raise ValueError(f"Invalid hit index {k}")
            hits = [child["hits"][i] for i in ids]
            parents = tuple(sorted(h["parentRecHitIndex"] for h in hits))
            if len(set(parents)) != len(parents):
                raise ValueError(f"Duplicate parent cluster in track {k}")
            layers = {h["layer"] for h in hits}
            good = len(layers) >= 5 and {0,5} <= layers and t["ndf"] > 0 and 0 <= t["chi2"] < 3*t["ndf"]
            accepted = j < len(decisions) and decisions[j] == "accepted"
            tracks.append((parents, good, len(layers)==6, accepted))
        if tracks:
            records[k] = tracks
    if not versions:
        raise ValueError(f"No events in {run}")
    return versions,records,dict(run=run.name, events=len(versions), events_with_tracks=len(records),
                                 versions=dict(Counter(versions.values())), wall_seconds=_elapsed(run),
                                 diagnostics_events=diagnostics, attempts=dict(pulls.attempts),
                                 missing_pull_states=pulls.missing, pulls=pulls.report())


def _counts(old, new):
    return dict(original=sum(old.values()), candidate=sum(new.values()), kept=sum((old & new).values()),
                lost=sum((old-new).values()), new=sum((new-old).values()))


def compare(original, candidate):
    """Return JSON-ready paired comparisons and per-run CKF diagnostic summaries."""
    a, old, before = _scan(Path(original))
    b, new, after = _scan(Path(candidate))
    shared = a.keys() & b.keys()
    if not shared:
        raise ValueError("No common (run number, TF, event) keys")
    pairs = Counter((a[k],b[k]) for k in shared)
    report = dict(original=before, candidate=after, shared_events=len(shared),
                  original_only_events=len(a)-len(shared), candidate_only_events=len(b)-len(shared),
                  version_pairs={f"v{i}->v{j}":n for (i,j),n in sorted(pairs.items())},
                  matching="Common (run, TF, event); exact multiset of sorted fitted parentRecHitIndex sets, excluding outliers.",
                  good_definition="At least 5 fitted layers including L0 and L5, saved chi2/NDF < 3.",
                  pull_definition="All recorded CKF attempt states, including outliers and repeats. Residual / marginal prediction sigma in local axes. Crossing uses physical tile halves. Slope uses first and last observed point, not truth.")
    for i,name in enumerate(("resolved","good","all_six","alignment_accepted")):
        def keys(records):
            return Counter((k,t[0]) for k,rows in records.items() if k in shared for t in rows if i==0 or t[i])
        baseline, test = keys(old), keys(new)
        report[name] = _counts(baseline, test)
        for label,delta in (("lost",baseline-test), ("new",test-baseline)):
            report[name][label+"_examples"] = [
                dict(run=k[0],tf=k[1],event=k[2],original_version=a[k],candidate_version=b[k],parents=list(h))
                for k,h in sorted(delta.elements())[:10]]
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original",type=Path)
    parser.add_argument("candidate",type=Path)
    parser.add_argument("--output",type=Path)
    args = parser.parse_args()
    result = json.dumps(compare(args.original,args.candidate), indent=2, allow_nan=False)
    if args.output:
        with args.output.open("x") as stream:
            print(result,file=stream)
    else:
        print(result)

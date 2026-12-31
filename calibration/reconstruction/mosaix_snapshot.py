"""Compare final monitoring histograms with the last published snapshot."""
import json


def compare_snapshot(final, snap, meta):
    count = meta.get("layer_count", 6)
    if type(count) is not int or not 4 <= count <= 7:
        raise ValueError("Invalid snapshot layer count")
    windows = any(k.startswith("delta_window_") for k in meta["entries"])
    expected = 5 * count + 5 + (8 * (count - 1) if windows else 0)
    if "corr_x_adj0_l1" in meta["entries"]:
        tags = ("", "_w0", "_w1", "_w2") if windows else ("",)
        pairs = {f"corr_{axis}{tag}_adj{i}_l{i+1}" for axis in "xy" for tag in tags for i in range(count - 1)}
        if not pairs <= meta["entries"].keys():
            raise ValueError("Incomplete adjacent correlations")
        expected += len(pairs)
        # Older snapshots contain only a run reference and adjacent pairs.
        if any("_pair" in key for key in meta["entries"]):
            other = {f"corr_{axis}{tag}_pair{i}_l{j}" for axis in "xy" for tag in tags
                     for i in range(count) for j in range(i+2, count) if meta["reference_layer"] not in (i, j)}
            if not other <= meta["entries"].keys():
                raise ValueError("Incomplete selectable reference correlations")
            expected += len(other)
    if "raw_hits_per_tf" in meta["entries"]:
        expected += 1
        if meta["entries"]["raw_hits_per_tf"] != meta["timeframes"]:
            raise ValueError("Invalid raw hit distribution count")
    names = [f"raw_hits_per_tf_l{i}" for i in range(count)]
    if any(name in meta["entries"] for name in names):
        expected += len(names)
        mask = meta.get("active_layer_mask", 63)
        for i, name in enumerate(names):
            if meta["entries"].get(name) != (meta["timeframes"] if mask & (1 << i) else 0):
                raise ValueError(f"Invalid layer raw hit distribution count: {name}")
    if "pixel_mask_counts" in meta["entries"]:
        expected += 1
    if "mean_tracks_window" in meta:
        expected += 1
        if meta["entries"].get("track_multiplicity") != meta["timeframes"]:
            raise ValueError("Invalid parent track multiplicity")
        for run, count in meta["run_numbers"].items():
            suffix = f"_run{run}" if len(meta["run_numbers"]) > 1 else ""
            for key in ("tracks_per_timeframe", "mean_tracks_per_timeframe"):
                a, b = final.Get(key + suffix), snap.Get(key + suffix)
                if not a or not b or a.GetN() != count or b.GetN() != count:
                    raise ValueError(f"Invalid timeframe graph {key}{suffix}")
                if any(a.GetPointX(i) != b.GetPointX(i) or a.GetPointY(i) != b.GetPointY(i)
                       for i in range(count)):
                    raise ValueError(f"Snapshot graph mismatch {key}{suffix}")
    if (json.loads(str(final.Get("track_summary").GetString())) != meta["track_summary"]
            or json.loads(str(snap.Get("snapshot_metadata").GetString())) != meta
            or len(meta["entries"]) != expected):
        raise ValueError("Snapshot metadata or histogram inventory")
    for name, entries in meta["entries"].items():
        a, b = final.Get(name), snap.Get(name)
        if not (a.GetEntries() == b.GetEntries() == entries and a.ClassName() == b.ClassName()
                and a.GetNcells() == b.GetNcells()):
            raise ValueError(f"Invalid snapshot histogram {name}")
        bins = memoryview(a.GetArray())[:a.GetNcells()]
        if bins != memoryview(b.GetArray())[:b.GetNcells()]:
            raise ValueError(f"Snapshot bin mismatch {name}")
        yield name, bins

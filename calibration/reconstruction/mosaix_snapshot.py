"""Compare final monitoring histograms with the last published snapshot."""
import json


def compare_snapshot(final, snap, meta):
    if (json.loads(str(final.Get("track_summary").GetString())) != meta["track_summary"]
            or json.loads(str(snap.Get("snapshot_metadata").GetString())) != meta
            or len(meta["entries"]) != (75 if any(k.startswith("delta_window_") for k in meta["entries"]) else 35)):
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

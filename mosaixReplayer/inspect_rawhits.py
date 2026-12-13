"""Inspect event-based MOSAIX digitization for offline mapping validation only."""
import argparse
import json
from pathlib import Path

from geometry.mosaix import decode


def inspect(path):
    import ROOT  # Load PODIO dictionaries.
    from podio import reading

    events = []
    for frame in reading.get_reader(str(path)).get("events"):
        if not {"EventHeader", "MosaixRawHits"} <= set(frame.getAvailableCollections()):
            raise ValueError("Missing EventHeader or MosaixRawHits")
        if len(frame.get("EventHeader")) != 1:
            raise ValueError("Expected one EventHeader per event")
        layers = [[] for _ in range(6)]
        for hit in frame.get("MosaixRawHits"):
            cell_id = int(hit.getCellID())
            layer, tile, column, row = decode(cell_id)
            charge, timestamp = int(hit.getCharge()), int(hit.getTimeStamp())
            if not (-2**31 <= charge < 2**31 and -2**31 <= timestamp < 2**31):
                raise ValueError("RawTrackerHit charge/timeStamp outside signed int32")
            layers[layer].append({"cell_id": cell_id, "tile": tile, "column": column,
                                  "row": row, "charge": charge, "timestamp_ps": timestamp})
        events.append({"layers": layers})
    if not events:
        raise ValueError("Input ROOT contains no events")
    return events


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    events = inspect(args.input)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump({"schema": "mosaix-event-rawhit-inspection-v1",
                   "scope": "offline-only; not continuous readout or hardware RAW",
                   "events": events}, stream, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()

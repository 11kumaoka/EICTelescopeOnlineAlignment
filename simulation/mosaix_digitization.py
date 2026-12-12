"""Run official EICrecon digitization and audit persisted MOSAIX RawTrackerHits."""

import argparse
from collections import Counter
from itertools import zip_longest
import math
import os
from pathlib import Path
import shutil
import xml.etree.ElementTree as ET

from geometry.mosaix import DESCRIPTOR, READOUT, decode
from research_common import REPO, digest, done, execute, write_json


RAW_COLLECTION = "MosaixRawHits"
ASSOCIATION_COLLECTION = "MosaixRawHitAssociations"
LINK_COLLECTION = "MosaixRawHitLinks"
PLUGIN = "MosaixDigitization"
OUTPUT_FILENAME = "digitized.edm4eic.root"
CONDITIONS = {"threshold_keV": 0.0, "time_resolution_ns": 0.0}


def event_frames(path):
    import ROOT  # Make EDM dictionaries available to Podio readers.
    from podio import reading

    yield from reading.get_reader(str(path)).get("events")


def input_collections(path):
    names = None
    count = 0
    for frame in event_frames(path):
        available = set(frame.getAvailableCollections())
        if names is None:
            names = available
        if available != names:
            raise ValueError("Source collection names vary between events")
        count += 1
    if not count or not {"EventHeader", READOUT} <= names:
        raise ValueError(f"Expected events with EventHeader and {READOUT}")
    if names & {RAW_COLLECTION, LINK_COLLECTION, ASSOCIATION_COLLECTION}:
        raise ValueError("Source already contains MOSAIX digitization outputs")
    return sorted(names), count


def rounded(value):
    """Match C++ llround for the signed integer payload."""
    return math.floor(value + 0.5) if value >= 0 else math.ceil(value - 0.5)


def expected_payload(hits):
    payload = {}
    for hit in hits:
        cell = int(hit.getCellID())
        decode(cell)
        edep = float(hit.getEDep())
        time = float(hit.getTime())
        if not math.isfinite(edep) or edep < 0 or not math.isfinite(time):
            raise ValueError(f"Nonphysical simulated deposit or time for CellID {cell}")
        charge = rounded(edep * 1e6)
        # The fixed EICrecon release converts double ps to int32 by truncation.
        stamp = int(time * 1e3)
        previous = payload.get(cell)
        payload[cell] = (charge, stamp) if previous is None else (
            previous[0] + charge, min(previous[1], stamp)
        )
    return payload


def header_fields(frame):
    headers = frame.get("EventHeader")
    if len(headers) != 1:
        raise ValueError("Expected exactly one EventHeader per event")
    header = headers[0]
    return (int(header.getRunNumber()), int(header.getEventNumber()),
            int(header.getTimeStamp()), float(header.getWeight()))


def audit(source, target, source_collections, count, output_collections):
    events = []
    for index, (input_frame, output_frame) in enumerate(zip_longest(event_frames(source), event_frames(target))):
        if input_frame is None or output_frame is None:
            raise ValueError("The persisted event counts differ")
        header = header_fields(input_frame)
        if header != header_fields(output_frame):
            raise ValueError(f"Event {index} changed its EventHeader")
        names = set(output_frame.getAvailableCollections())
        if names != set(source_collections) | set(output_collections):
            raise ValueError(f"Event {index} has unexpected output collections: {sorted(names)}")
        simulated = input_frame.get(READOUT)
        persisted = output_frame.get(READOUT)
        if len(simulated) != len(persisted):
            raise ValueError(f"Event {index} lost source SimTrackerHits")
        expected = expected_payload(simulated)
        raw = output_frame.get(RAW_COLLECTION)
        actual = {}
        rows = []
        for hit in raw:
            cell = int(hit.getCellID())
            layer, tile, column, row = decode(cell)
            if cell in actual:
                raise ValueError(f"Event {index} has duplicate RawTrackerHit CellID {cell}")
            charge = int(hit.getCharge())
            timestamp = int(hit.getTimeStamp())
            actual[cell] = charge, timestamp
            rows.append({"cell_id": cell, "layer": layer, "tile": tile, "column": column,
                         "row": row, "charge": charge, "timestamp_ps": timestamp})
        if expected != actual:
            raise ValueError(f"Event {index} raw payload differs from threshold-free SiliconTrackerDigi expectation"
                             f" (expected {expected}, observed {actual})")
        events.append({
            "event_index": index,
            "run_number": header[0],
            "event_number": header[1],
            "sim_tracker_hits": len(simulated),
            "raw_tracker_hits": len(raw),
            "raw_hits_per_layer": dict(sorted(Counter(row["layer"] for row in rows).items())),
            "relations": {name: len(output_frame.get(name)) for name in output_collections
                          if name != RAW_COLLECTION},
            "hits": rows,
        })
    if len(events) != count:
        raise ValueError(f"Expected {count} persisted events, found {len(events)}")
    return {
        "event_count": count,
        "sim_tracker_hits": sum(event["sim_tracker_hits"] for event in events),
        "raw_tracker_hits": sum(event["raw_tracker_hits"] for event in events),
        "collections": sorted(set(source_collections) | set(output_collections)),
        "events": events,
    }


def digitize(simulation, geometry, build, output_dir):
    output = Path(output_dir).resolve()
    if not output.is_relative_to(REPO / "result") or output == REPO / "result":
        raise ValueError("Use a new child directory of result/")
    simulation, geometry, build = (Path(path).resolve() for path in (simulation, geometry, build))
    executable = shutil.which("eicrecon")
    if executable is None:
        raise RuntimeError("The installed eicrecon command is required")
    plugin = build / f"{PLUGIN}.so"
    descriptor = ET.parse(geometry).findtext(f"./readouts/readout[@name='{READOUT}']/id")
    if descriptor is None or descriptor.strip() != DESCRIPTOR:
        raise ValueError(f"Compact is missing the shared {READOUT} CellID descriptor")
    input_digests = {path: digest(path) for path in (simulation, geometry, plugin)}
    names, count = input_collections(simulation)
    outputs = [RAW_COLLECTION, LINK_COLLECTION, ASSOCIATION_COLLECTION]
    output.mkdir(parents=True)
    target = output / OUTPUT_FILENAME
    env = os.environ.copy()
    env["JANA_PLUGIN_PATH"] = os.pathsep.join(part for part in (str(build), env.get("JANA_PLUGIN_PATH")) if part)
    env["LD_LIBRARY_PATH"] = os.pathsep.join(part for part in (str(build), env.get("LD_LIBRARY_PATH")) if part)
    command = [executable, "-Pplugins_to_ignore=default",
               f"-Pplugins=log,dd4hep,evaluator,acts,algorithms_init,podio,{PLUGIN}",
               "-Pnthreads=1", f"-Pjana:nevents={count}", "-Pacts:MaterialMap=",
               f"-Pdd4hep:xml_files={geometry}", f"-Ppodio:output_file={target}",
               "-Ppodio:output_collections=" + ",".join(names + outputs), str(simulation)]
    execute(command, output, env=env)
    report = audit(simulation, target, names, count, outputs)
    if any(digest(path) != sha for path, sha in input_digests.items()):
        raise RuntimeError("Digitization changed an input or plugin")
    write_json(output / "digitization_qa.json", {
        "algorithm": "eicrecon::SiliconTrackerDigi",
        "conditions": CONDITIONS,
        "sim_collection": READOUT,
        "raw_collection": RAW_COLLECTION,
        "raw_type": "edm4eic::RawTrackerHit",
        "root": target.name,
        "input_sha256": {str(path): sha for path, sha in input_digests.items()},
        "charge_convention": "signed int32, sum of per-deposit llround(EDep_GeV * 1e6)",
        "timestamp_convention": "signed int32, earliest per-cell int(sim_time_ns * 1e3) in ps, truncated toward zero",
        **report,
    })
    done(output, passed=True, events=count, raw_tracker_hits=report["raw_tracker_hits"])
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help=f"PODIO ROOT with {READOUT} and EventHeader")
    parser.add_argument("--geometry", type=Path, required=True, help="MOSAIX compact used to generate the input")
    parser.add_argument("--build", type=Path, required=True, help=f"Directory containing {PLUGIN}.so")
    parser.add_argument("--output-dir", type=Path, required=True, help="New directory under result/")
    args = parser.parse_args()
    digitize(args.input, args.geometry, args.build, args.output_dir)


if __name__ == "__main__":
    main()

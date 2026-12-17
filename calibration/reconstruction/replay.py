"""Reconstruct a selected range of saved channel frames into a separate ROOT pass."""

import argparse
import json
from pathlib import Path

from calibration.alignment.svt_holdout import holdout_identities, reconstruct_holdout
from research_common import digest, write_json


def replay(build, source, first, stop, geometry, output, version):
    import ROOT  # Load the runtime dictionaries before PODIO.
    from podio import reading, root_io

    if first < 0 or stop <= first:
        raise ValueError("Expected a nonempty half-open input range")
    source_hash, geometry_hash = digest(source), digest(geometry)
    output.mkdir()
    selection = output / "channels.root"
    reader = reading.get_reader(str(source))
    writer = root_io.Writer(str(selection))
    count = 0
    for index, frame in enumerate(reader.get("events")):
        if index >= stop:
            break
        if index >= first:
            writer.write_frame(frame, "events")
            count += 1
    writer._writer.finish()
    if count != stop - first:
        raise ValueError("Requested range exceeds saved input")
    identities = holdout_identities(selection)
    accepted = reconstruct_holdout(build, output / "reconstruction", geometry, selection,
                                   identities, full_output=True)
    if digest(source) != source_hash or digest(geometry) != geometry_hash:
        raise ValueError("Saved input or correction geometry changed during replay")
    result = {
        "source": str(source), "source_sha256": source_hash,
        "geometry": str(geometry), "geometry_sha256": geometry_hash,
        "snapshot_version": version, "first_input_entry": first, "stop_input_entry": stop,
        "entries": count, "accepted_tracks": len(accepted),
        "root": str(output / "reconstruction/reco.root"),
    }
    write_json(output / "replay.json", result)
    return result


def applied_geometry(mailbox, version):
    if version <= 0:
        raise ValueError("Use --geometry to replay the startup XML (version 0)")
    state = json.loads((mailbox / "active.json").read_text())
    candidate = json.loads((mailbox / f"parent-{version - 1}.json").read_text())
    geometry = mailbox / f"geometry-{version}.xml"
    if (state["version"] < version or candidate["run_id"] != state["run_id"]
            or candidate["parent_version"] != version - 1 or candidate["validated"] is not True
            or candidate["identity"] != state["identity"]
            or candidate.get("geometry_sha256") != digest(geometry)):
        raise ValueError("No matching applied geometry and checksum for the requested version")
    return geometry


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--first", required=True, type=int)
    parser.add_argument("--stop", required=True, type=int)
    snapshot = parser.add_mutually_exclusive_group(required=True)
    snapshot.add_argument("--geometry", type=Path)
    snapshot.add_argument("--mailbox", type=Path)
    parser.add_argument("--version", required=True, type=int)
    parser.add_argument("--build", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.version < 0:
        parser.error("Snapshot version must be nonnegative")
    geometry = (args.geometry.resolve() if args.geometry else
                applied_geometry(args.mailbox.resolve(), args.version))
    result = replay(args.build.resolve(), args.source.resolve(), args.first, args.stop,
                    geometry, args.output.resolve(), args.version)
    print(f"{result['entries']} entries, {result['accepted_tracks']} accepted tracks: {result['root']}")


if __name__ == "__main__":
    main()

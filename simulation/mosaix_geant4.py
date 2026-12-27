"""Run small MOSAIX Geant4 smoke cases with the official npsim pencil gun."""

import argparse
import math
import os
from pathlib import Path
import shutil

from geometry.mosaix import Geometry, LAYERS, READOUT, TILES, decode, load_config, volume_id
from geometry.transforms import matvec
from research_common import REPO, digest, done, execute, stage, write_json
from simulation.geant4 import gun_arguments, inspect_simulation
from simulation.generate_beam import GENERATION_FILE, HEPMC_FILE, PROFILE_FILE, load_generation
from simulation.hepmc3_writer import read_beam_primaries


DIRECTION = (1.0, 0.0, 0.0)
ENERGY_GEV = 2.0
PARTICLE = "e-"
POSITION_TOLERANCE_MM = 0.0001


def intersects_box(origin, direction, half_size):
    """Test a forward line in the Tile-local frame against the sensitive box."""
    entry, exit = 0.0, math.inf
    for coordinate, slope, half in zip(origin, direction, half_size):
        if abs(slope) < 1e-15:
            if abs(coordinate) > half:
                return False
            continue
        endpoints = sorted(((-half - coordinate) / slope, (half - coordinate) / slope))
        entry = max(entry, endpoints[0])
        exit = min(exit, endpoints[1])
    return entry <= exit


def pencil_probes(geometry):
    """Select fixed gun positions and independently check straight-ray coverage."""
    first_tile = geometry.tile_pose(0, 0).translation
    last_tile = geometry.tile_pose(0, TILES - 1).translation
    neighbors = [geometry.tile_pose(0, tile).translation for tile in (2, 3)]
    between = tuple((a + b) / 2 for a, b in zip(*neighbors))
    origin_x = geometry.layer_pose(0).translation[0] - 1.0
    half = tuple(size / 2 for size in geometry.tile_size_mm)
    probes = []
    for name, point, tile in (
        ("tile0", first_tile, 0),
        (f"tile{TILES - 1}", last_tile, TILES - 1),
        ("tile_gap", between, None),
    ):
        position = (origin_x, *point[1:])
        crossings = set()
        for layer in range(LAYERS):
            for tile_id in range(TILES):
                inverse = geometry.tile_pose(layer, tile_id).inverse()
                if intersects_box(inverse.apply(position), matvec(inverse.rotation, DIRECTION), half):
                    crossings.add((layer, tile_id))
        # A flipped layer can put a different tile on the same global ray.
        if tile is None:
            valid = not crossings
        else:
            valid = ((0, tile) in crossings and
                     sorted(layer for layer, _ in crossings) == list(range(LAYERS)))
        if not valid:
            raise ValueError(f"{name}: unexpected pencil coverage {sorted(crossings)}")
        probes.append({"name": name, "position_mm": position, "expected_tiles": sorted(crossings)})
    return probes


def xyz(vector):
    return float(vector.x), float(vector.y), float(vector.z)


def inspect_hits(path, geometry, probe, event_count):
    """Read back real EDM4hep events and verify address and position together."""
    import ROOT  # Load the EDM dictionaries before podio opens the file.
    from podio import reading

    half = tuple(size / 2 for size in geometry.tile_size_mm)
    pitch = geometry.config["pixel_pitch_mm"]
    expected_tiles = {tuple(address) for address in probe["expected_tiles"]}
    details = []
    for index, frame in enumerate(reading.get_reader(str(path)).get("events")):
        primaries = [
            particle for particle in frame.get("MCParticles") if particle.getGeneratorStatus() == 1
        ]
        if len(primaries) != 1 or primaries[0].getPDG() != 11:
            raise RuntimeError(f"{probe['name']} event {index}: expected a single electron primary")
        vertex = xyz(primaries[0].getVertex())
        if math.dist(vertex, probe["position_mm"]) > 1e-9:
            raise RuntimeError(f"{probe['name']} event {index}: vertex differs from the pencil position")
        records = []
        observed = set()
        for hit in frame.get(READOUT):
            cell = int(hit.getCellID())
            layer, tile, column, row = decode(cell)
            point = xyz(hit.getPosition())
            local = geometry.tile_pose(layer, tile).inverse().apply(point)
            if not all(math.isfinite(x) and abs(x) <= size + POSITION_TOLERANCE_MM
                       for x, size in zip(local, half)):
                raise RuntimeError(f"{probe['name']} event {index}: hit {cell} lies outside its Tile")
            pixel = geometry.pixel_local(column, row)
            if any(abs(local[axis] - pixel[axis]) > pitch[axis] / 2 + POSITION_TOLERANCE_MM
                   for axis in range(2)):
                raise RuntimeError(f"{probe['name']} event {index}: hit {cell} lies outside its Pixel")
            observed.add((layer, tile))
            records.append({
                "cell_id": cell,
                "volume_id": volume_id(cell),
                "address": {"layer": layer, "tile": tile, "column": column, "row": row},
                "position_mm": point,
                "tile_local_position_mm": local,
                "pixel_global_center_mm": geometry.pixel_global(layer, tile, column, row),
                "energy_deposit_GeV": float(hit.getEDep()),
                "time_ns": float(hit.getTime()),
            })
        if observed != expected_tiles:
            raise RuntimeError(
                f"{probe['name']} event {index}: Tile coverage {sorted(observed)} "
                f"differs from {sorted(expected_tiles)}"
            )
        details.append({
            "event_index": index,
            "primary_vertex_mm": vertex,
            "primary_momentum_GeV": xyz(primaries[0].getMomentum()),
            "hits": records,
        })
    if len(details) != event_count:
        raise RuntimeError(f"{probe['name']}: expected {event_count} persisted events, found {len(details)}")
    return {
        "events": event_count,
        "sim_tracker_hits": sum(len(event["hits"]) for event in details),
        "event_details": details,
    }


def simulate(output_dir, *, config=None, pose="nominal", events=1, seed=20261212):
    """Generate XML, run three pencils in separate processes, and audit the ROOT files."""
    output = Path(output_dir).resolve()
    if not output.is_relative_to(REPO / "result") or output == REPO / "result":
        raise ValueError("Use a new child directory of result/")
    if type(events) is not int or events <= 0 or type(seed) is not int or not 0 < seed < 2**31 - 2:
        raise ValueError("Use positive events and a positive seed with space for three 31-bit seeds")
    npsim = shutil.which("npsim")
    if npsim is None:
        raise RuntimeError("The installed npsim command is required")
    geometry = Geometry(config, pose=pose)
    probes = pencil_probes(geometry)
    output.mkdir(parents=True)
    compact = output / "geometry.xml"
    geometry.write_xml(compact)
    geometry_sha = digest(compact)
    write_json(output / "configuration.json", {
        "config": geometry.config,
        "pose": pose,
        "compact_sha256": geometry_sha,
        "image": os.environ.get("TESTBENCH_IMAGE"),
        "npsim": {"path": npsim, "sha256": digest(Path(npsim).resolve())},
        "collection": READOUT,
        "gun": {"particle": PARTICLE, "energy_GeV": ENERGY_GEV, "direction": DIRECTION},
        "physics_list": "FTFP_BERT",
        "events_per_probe": events,
        "first_seed": seed,
        "probes": probes,
    })
    reports = {}
    for index, probe in enumerate(probes):
        run = stage(output, probe["name"])
        target = run / "events.edm4hep.root"
        command = [
            npsim, "--compactFile", compact, "--runType", "batch",
            "--numberOfEvents", events, "--random.seed", seed + index,
            "--physics.list", "FTFP_BERT",
            "--outputConfig.forceEDM4HEP", "--outputFile", target,
            *gun_arguments("pencil", particle=PARTICLE, energy_gev=ENERGY_GEV,
                           position_mm=probe["position_mm"], direction=DIRECTION),
        ]
        execute(command, run)
        reports[probe["name"]] = {
            "root": str(target.relative_to(output)),
            "seed": seed + index,
            "expected_tiles": probe["expected_tiles"],
            **inspect_hits(target, geometry, probe, events),
        }
        write_json(run / "simulation_qa.json", reports[probe["name"]])
    write_json(output / "simulation_qa.json", {"collection": READOUT, "probes": reports})
    done(output, passed=True, geometry_sha256=geometry_sha)



def simulate_generated(output, generation, *, config=None, pose="nominal", seed=20261212):
    """Transport saved global KEK primaries through the common MOSAIX compact."""
    output = output.resolve()
    if output == REPO / "result" or not output.is_relative_to(REPO / "result"):
        raise ValueError("Use a new child directory of result/")
    if not 0 < seed < 2**31:
        raise ValueError("Use a positive 31-bit seed")
    npsim = shutil.which("npsim")
    if npsim is None:
        raise RuntimeError("The installed npsim command is required")
    _, manifest, hashes = load_generation(generation)
    geometry = Geometry(config, pose=pose)
    output.mkdir(parents=True)
    compact = output / "geometry.xml"
    geometry.write_xml(compact)
    compact_sha = digest(compact)
    for name in (PROFILE_FILE, HEPMC_FILE, GENERATION_FILE):
        shutil.copyfile(generation / name, output / name)
        if digest(output / name) != hashes[name]:
            raise ValueError(f"Generation changed while copying {name}")

    primaries = output / HEPMC_FILE
    target = output / "events.edm4hep.root"
    execute([npsim, "--compactFile", compact, "--runType", "batch",
             "--numberOfEvents", manifest["events"], "--random.seed", seed,
             "--physics.list", "FTFP_BERT", "--inputFiles", primaries,
             "--hepmc3.useHepMC3", "true", "--outputConfig.forceEDM4HEP",
             "--outputFile", target], output)
    qa = inspect_simulation(target, manifest["events"],
                            generated_primaries=read_beam_primaries(primaries),
                            expected_primary_time_ns=0., hit_collections=(READOUT,))
    for event in qa["event_details"]:
        for hit in event["hits"][READOUT]:
            decode(hit["cell_id"])
    if digest(compact) != compact_sha or any(digest(output / name) != sha for name, sha in hashes.items()):
        raise ValueError("Transport inputs changed during production")
    write_json(output / "simulation_qa.json", qa)
    done(output, passed=True, stage="mosaix-generated-transport",
         geometry_sha256=compact_sha, generator_sha256=hashes[GENERATION_FILE],
         collection=READOUT)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--pose", default="nominal", help="Named configuration pose, default nominal")
    parser.add_argument("--events", type=int, help="Events per pencil position (default 1)")
    parser.add_argument("--seed", type=int, default=20261212, help="First of three consecutive seeds")
    parser.add_argument("--generated-beam", type=Path)
    args = parser.parse_args()
    config = load_config(args.config) if args.config else None
    if args.generated_beam is not None:
        if args.events is not None:
            parser.error("--generated-beam uses the saved event count")
        simulate_generated(args.output_dir, args.generated_beam.resolve(),
                           config=config, pose=args.pose, seed=args.seed)
    else:
        simulate(args.output_dir, config=config, pose=args.pose,
                 events=1 if args.events is None else args.events, seed=args.seed)


if __name__ == "__main__":
    main()

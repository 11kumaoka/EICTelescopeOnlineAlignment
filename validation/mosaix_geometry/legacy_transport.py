"""Run the existing seven-layer native geometry through the pinned npsim."""
import argparse
from pathlib import Path

from geometry.prepare import prepare
from research_common import REPO, done, execute, stage, write_json
from simulation.geant4 import gun_arguments, gun_configuration, inspect_simulation, simulation_geometry


def run(output):
    output = output.resolve()
    if not output.is_relative_to(REPO / "result") or output == REPO / "result":
        raise ValueError("Use a new directory under this worktree's result/")
    output.mkdir(parents=True)
    fixture = output / "geometry"
    prepare(fixture)
    compact = output / "simulation.xml"
    simulation_geometry(fixture / "nominal.xml", compact)
    transport = stage(output, "transport")
    target = transport / "events.edm4hep.root"
    execute(["npsim", "--compactFile", compact, "--runType", "batch",
             "--numberOfEvents", 1, "--random.seed", 20261212, "--physics.list", "FTFP_BERT",
             "--outputConfig.forceEDM4HEP", "--outputFile", target, *gun_arguments("pencil")], transport)
    qa = inspect_simulation(target, 1, gun_configuration())
    for event in qa["event_details"]:
        for name, expected in {"SiMAPSHits": set(range(5)), "MPGDHits": {5}, "ACLGADHits": {6}}.items():
            layers = {(hit["cell_id"] >> 11) & 63 for hit in event["hits"][name]}
            if layers != expected:
                raise RuntimeError(f"{name} layers {sorted(layers)} != expected {sorted(expected)}")
    write_json(output / "simulation_qa.json", qa)
    done(output, passed=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    run(parser.parse_args().output)

"""Build the MOSAIX six-plane regression, including its invalid placement."""
import argparse
import json
from pathlib import Path

from geometry.mosaix import load_config as load_geometry_config
from geometry.mosaix.model import REPO, format_mm, layer_frame, pose_frames, render_compact

DEFAULT_CONFIG = Path(__file__).with_name("phase2_fixture.json")
POSES = ("nominal", "corrected", "repeated")


def load_config(path):
    config = load_geometry_config(path)
    if len(config["updates"]) != 2:
        raise ValueError("Require two batches of updates for the cumulative correction regression")
    return config


def materialize(config, name, frames, *, invalid=False):
    tree, expected = render_compact(config, frames, name=name, detector_name="MosaixFixture",
                                    readout="MosaixFixtureHits", acts_metadata=True)
    if invalid:
        # Isolate a single otherwise-valid Air-module containment failure at L1/T0.
        component = tree.find(".//module[@name='FixtureRSUL1']/module_component/position")
        component.set("z", format_mm(config["module_size_mm"][2] / 2 + 1.))
    return tree, expected


def generate(output, config):
    frames = pose_frames(config)
    scenarios = {name: materialize(config, name, frames[name]) for name in POSES}
    invalid, _ = materialize(config, "invalid", frames["nominal"], invalid=True)
    output.mkdir(parents=True, exist_ok=False)
    for name, (tree, _) in scenarios.items():
        tree.write(output / f"{name}.xml", encoding="utf-8")
    invalid.write(output / "invalid.xml", encoding="utf-8")
    manifest = {"configuration": config,
                "expected_tiles": {name: expected for name, (_, expected) in scenarios.items()}}
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(REPO / "result") or output == REPO / "result":
        parser.error("output must be a new directory under this worktree's result/")
    generate(output, load_config(args.config))

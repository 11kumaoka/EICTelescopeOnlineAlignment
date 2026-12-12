"""Generate the one-plane constructor regression using the shared renderer."""
import argparse
from pathlib import Path

from geometry.mosaix.model import REPO, layer_frame, load_config, render_compact
from geometry.transforms import axis_rotation, multiply

ANGLE = 0.03
TILT = 0.02
SHIFT = (0.35, 0.40, 0.60)  # module x/y/z, in mm


def compact(corrected):
    config = load_config(Path(__file__).with_name("phase2_fixture.json"))
    layer = layer_frame(config["layer_x_mm"][0], 0)
    if corrected:
        global_rotation = multiply(axis_rotation("x", ANGLE), axis_rotation("z", -TILT))
        global_shift = (SHIFT[2], -SHIFT[0], -SHIFT[1])
        layer = layer.updated(global_rotation, global_shift, layer.translation)
    tree, _ = render_compact(config, [layer], name="corrected" if corrected else "nominal",
                             detector_name="MosaixFixture", readout="MosaixFixtureHits",
                             acts_metadata=True)
    return tree


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(REPO / "result") or output == REPO / "result":
        parser.error("output must be a new directory under this worktree's result/")
    output.mkdir(parents=True)
    for name in ("nominal", "corrected"):
        compact(name == "corrected").write(output / f"{name}.xml", encoding="utf-8")

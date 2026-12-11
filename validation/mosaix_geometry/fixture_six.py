"""Build synthetic six-plane DD4hep compacts using the Phase 1 constructor."""
import argparse
import copy
import itertools
import json
import math
from pathlib import Path
import xml.etree.ElementTree as ET

from geometry.placements import xml_number
from geometry.transforms import RigidTransform, axis_rotation, multiply, rotation_exp, transpose
from validation.mosaix_geometry.compare import MODULE, close
from validation.mosaix_geometry.fixture import LENGTH, REPO, THICKNESS, WIDTH, compact

DEFAULT_CONFIG = Path(__file__).with_name("phase2_fixture.json")
POSES = ("nominal", "corrected", "repeated")
TILE_HALF = (WIDTH / 2, LENGTH / 2, THICKNESS / 2)
TOLERANCE = 1e-9  # mm


def finite_vector(values, count, name, *, positive=False):
    if not isinstance(values, list) or len(values) != count or any(
        type(v) not in (int, float) or not math.isfinite(v) or (positive and v <= 0)
        for v in values
    ):
        raise ValueError(f"Invalid {name}")
    return values


def load_config(path):
    config = json.loads(path.read_text())
    if not isinstance(config, dict) or set(config) != {
        "layer_x_mm", "tile_spacing_mm", "module_size_mm",
        "tube_radial_margins_mm", "tube_length_mm", "updates",
    }:
        raise ValueError("Unexpected six-plane fixture configuration fields")
    finite_vector(config["layer_x_mm"], 6, "layer_x_mm", positive=True)
    finite_vector(config["tile_spacing_mm"], 2, "tile_spacing_mm", positive=True)
    finite_vector(config["module_size_mm"], 3, "module_size_mm", positive=True)
    finite_vector(config["tube_radial_margins_mm"], 2, "tube_radial_margins_mm", positive=True)
    finite_vector([config["tube_length_mm"]], 1, "tube_length_mm", positive=True)
    steps = config["updates"]
    if not isinstance(steps, list) or len(steps) != 2 or not all(isinstance(step, dict) for step in steps):
        raise ValueError("Require two batches of updates")
    for batch in steps:
        for layer, update in batch.items():
            if layer not in ("0", "1", "2", "3", "4", "5"):
                raise ValueError(f"Invalid layer in update: {layer}")
            if not isinstance(update, dict) or set(update) != {"translation_mm", "rotation_vector_rad"}:
                raise ValueError(f"Invalid update fields for layer {layer}")
            finite_vector(update["translation_mm"], 3, "translation_mm")
            finite_vector(update["rotation_vector_rad"], 3, "rotation_vector_rad")
    return config


def layer_frame(radius, layer):
    return RigidTransform(MODULE.rotation, (radius, 0., 0.), child=f"layer{layer}")


def nominal_tiles(layer, spacing):
    column_spacing, row_spacing = spacing
    if column_spacing < WIDTH + TOLERANCE or row_spacing < LENGTH + TOLERANCE:
        raise ValueError("Nominal tile spacing would overlap or touch")
    return [
        RigidTransform(axis_rotation("z", math.pi * (tile % 2)),
                       ((tile % 6 - 2.5) * column_spacing, (tile // 6 - 0.5) * row_spacing, 0.),
                       parent=f"layer{layer}", child=f"L{layer}T{tile}")
        for tile in range(12)
    ]


def pose_frames(config):
    """Apply ordered Global corrections about the current layer pivot."""
    current = [layer_frame(x, layer) for layer, x in enumerate(config["layer_x_mm"])]
    poses = {"nominal": current}
    for name, updates in zip(POSES[1:], config["updates"]):
        updated = current.copy()
        for layer, change in updates.items():
            pivot = current[int(layer)]
            updated[int(layer)] = pivot.updated(rotation_exp(change["rotation_vector_rad"]),
                                                change["translation_mm"], pivot.translation)
        poses[name] = updated
        current = updated
    return poses


def xml_angles(rotation):
    """Pinned DD4hep component chart Rx(xml.x) Ry(xml.y) Rz(xml.z)."""
    cy = math.hypot(rotation[0][0], rotation[0][1])
    if cy < 1e-6:
        raise ValueError("Ambiguous near-singular component rotation chart")
    x = math.atan2(-rotation[1][2], rotation[2][2])
    y = math.atan2(rotation[0][2], cy)
    z = math.atan2(-rotation[0][1], rotation[0][0])
    effective = multiply(axis_rotation("x", x),
                         multiply(axis_rotation("y", y), axis_rotation("z", z)))
    close(RigidTransform(effective), RigidTransform(rotation))
    return x, y, z


def ensure_tile_contained(tile, half_module):
    for signs in itertools.product((-1, 1), repeat=3):
        corner = tile.apply(tuple(sign * half for sign, half in zip(signs, TILE_HALF)))
        if any(abs(coord) > half - TOLERANCE for coord, half in zip(corner, half_module)):
            raise ValueError(f"{tile.child} exceeds Air module containment")


def ensure_envelopes_contained(root, config):
    constants = {node.get("name"): node.get("value") for node in root.findall("./define/constant")}
    world_half = [xml_number(root.find("./world/shape").get(f"d{axis}"), constants)
                  for axis in "xyz"]
    half_x, half_y, half_z = (x / 2 for x in config["module_size_mm"])
    inner_margin, outer_margin = config["tube_radial_margins_mm"]
    tube_half = config["tube_length_mm"] / 2
    last_outer = 0
    for x in config["layer_x_mm"]:
        inner, outer = x - inner_margin, x + outer_margin
        if inner < last_outer + TOLERANCE:
            raise ValueError("Invalid Tube radius or overlapping neighbouring Layer envelopes")
        if outer > min(world_half[:2]) - TOLERANCE or tube_half > world_half[2] - TOLERANCE:
            raise ValueError("Layer envelope exceeds World bounds")
        if (x - half_z < inner + TOLERANCE or math.hypot(x + half_z, half_x) > outer - TOLERANCE
                or half_y > tube_half - TOLERANCE):
            raise ValueError("Air module exceeds Tube containment")
        last_outer = outer


def format_mm(value):
    return f"{value:.17g}*mm"


def materialize(config, name, frames, *, invalid=False):
    tree = compact(False)
    root = tree.getroot()
    root.find("info").set("title", f"Synthetic MOSAIX six-plane fixture ({name})")
    ensure_envelopes_contained(root, config)
    detector = root.find("./detectors/detector[@name='MosaixFixture']")
    module_template = detector.find("module")
    layer_template = detector.find("layer")
    detector.remove(module_template)
    detector.remove(layer_template)
    for node in root.findall("./plugins/plugin/argument"):
        if node.get("value") == "layer_pattern: str=^layer0$":
            node.set("value", "layer_pattern: str=^layer[0-5]$")
    half_module = tuple(size / 2 for size in config["module_size_mm"])
    expected = []
    for layer, (radius, frame) in enumerate(zip(config["layer_x_mm"], frames)):
        module = copy.deepcopy(module_template)
        layout = copy.deepcopy(layer_template)
        module_name = f"FixtureRSUL{layer}"
        module.set("name", module_name)
        layout.attrib.update({"id": str(layer), "module": module_name})
        layout.find("rphi_layout").set("rc", format_mm(radius))
        inner, outer = config["tube_radial_margins_mm"]
        layout.find("barrel_envelope").attrib.update({
            "inner_r": format_mm(radius - inner), "outer_r": format_mm(radius + outer),
            "z_length": format_mm(config["tube_length_mm"]),
        })
        module.find("module_envelope").attrib.update({
            axis: format_mm(value)
            for axis, value in zip(("width", "length", "thickness"), config["module_size_mm"])
        })
        fixed_module = layer_frame(radius, layer)
        for tile, (component, local) in enumerate(zip(module.findall("module_component"),
                                                       nominal_tiles(layer, config["tile_spacing_mm"]))):
            global_pose = frame @ local
            corrected = fixed_module.inverse() @ global_pose
            ensure_tile_contained(corrected, half_module)
            if invalid and (layer, tile) == (1, 0):
                # Isolate a single invalid Air-module containment case.
                x, y, _ = corrected.translation
                corrected = RigidTransform(corrected.rotation, (x, y, half_module[2] + 1.),
                                           corrected.parent, corrected.child)
            component.find("position").attrib.update(
                {axis: format_mm(value) for axis, value in zip("xyz", corrected.translation)}
            )
            component.find("rotation").attrib.update(
                {axis: f"{value:.17g}" for axis, value in zip("xyz", xml_angles(corrected.rotation))}
            )
            column, row, normal = transpose(global_pose.rotation)
            expected.append(dict(layer=layer, tile=tile, center=global_pose.translation,
                                 column=column, row=row, normal=normal))
        detector.append(module)
        detector.append(layout)
    ET.indent(root)
    return tree, expected


def generate(output, config):
    frames = pose_frames(config)
    scenarios = {name: materialize(config, name, frame) for name, frame in frames.items()}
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

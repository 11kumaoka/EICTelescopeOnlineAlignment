"""Generate one-plane constructor fixtures. All placements are synthetic."""
import argparse
import math
from pathlib import Path
import xml.etree.ElementTree as ET

REPO = Path(__file__).resolve().parents[2]
SYSTEM = 201  # Private to this standalone compact.
WIDTH = 156 * 0.0228
LENGTH = 444 * 0.0208
THICKNESS = 0.05
ANGLE = 0.03
TILT = 0.02
SHIFT = (0.35, 0.40, 0.60)  # module x/y/z, in mm


def compact(corrected):
    root = ET.parse(REPO / "geometry/nominal/seven_layer_telescope.xml").getroot()
    root.find("info").set("title", "Synthetic MOSAIX one-plane constructor fixture")
    detectors = root.find("detectors")
    detectors.clear()
    assembly = ET.SubElement(detectors, "detector", id="25", name="Vertex",
                             type="DD4hep_SubdetectorAssembly")
    ET.SubElement(assembly, "composite", name="MosaixFixture")
    detector = ET.SubElement(detectors, "detector", id=str(SYSTEM), name="MosaixFixture",
                              type="DD4hep_SiTrackerBarrel", readout="MosaixFixtureHits")
    module = ET.SubElement(detector, "module", name="FixtureRSU")
    ET.SubElement(module, "module_envelope", width="31*mm", length="25*mm", thickness="2*mm")
    for tile in range(12):
        x = (tile % 6 - 2.5) * 4.5
        y = (tile // 6 - 0.5) * 11
        # Alternate the local pixel directions to test independent tile poses.
        angle = math.pi * (tile % 2)
        z = 0.0
        rx = 0.0
        ry = 0.0
        if corrected:
            # Rz(ANGLE) @ Ry(TILT) in the fixed module frame.
            z = -math.sin(TILT) * x + SHIFT[2]
            projected_x = math.cos(TILT) * x
            x, y = (math.cos(ANGLE) * projected_x - math.sin(ANGLE) * y + SHIFT[0],
                    math.sin(ANGLE) * projected_x + math.cos(ANGLE) * y + SHIFT[1])
            # The pinned constructor realizes Rx(xml.x) Ry(xml.y) Rz(xml.z).
            # Serialize the desired Rz(ANGLE) Ry(TILT) Rz(tile_angle) in that chart.
            ry = math.asin(math.cos(ANGLE) * math.sin(TILT))
            rx = math.atan2(-math.sin(ANGLE) * math.sin(TILT), math.cos(TILT))
            angle += math.atan2(math.sin(ANGLE), math.cos(ANGLE) * math.cos(TILT))
        component = ET.SubElement(module, "module_component", width=f"{WIDTH:.12g}*mm",
                                  length=f"{LENGTH:.12g}*mm", thickness=f"{THICKNESS}*mm",
                                  material="Silicon", sensitive="true")
        ET.SubElement(component, "position", x=f"{x:.17g}*mm", y=f"{y:.17g}*mm", z=f"{z:.17g}*mm")
        ET.SubElement(component, "rotation", x=f"{rx:.17g}", y=f"{ry:.17g}", z=f"{angle:.17g}")
    layer = ET.SubElement(detector, "layer", id="0", module="FixtureRSU")
    ET.SubElement(layer, "barrel_envelope", inner_r="245*mm", outer_r="257*mm", z_length="32*mm")
    ET.SubElement(layer, "rphi_layout", phi0="0", phi_tilt="0", nphi="1", rc="250*mm", dr="0")
    ET.SubElement(layer, "z_layout", dr="0", z0="0", nz="1")

    readouts = root.find("readouts")
    readouts.clear()
    readout = ET.SubElement(readouts, "readout", name="MosaixFixtureHits")
    ET.SubElement(readout, "segmentation", type="CartesianGridXY",
                  identifier_x="column", identifier_y="row", grid_size_x="0.0228*mm",
                  grid_size_y="0.0208*mm", offset_x="-1.767*mm", offset_y="-4.6072*mm")
    ET.SubElement(readout, "id").text = (
        "system:8,barrel:3,layer:6,module:6,sensor:4,column:32:8,row:40:9")
    plugins = root.find("plugins")
    plugins.clear()
    for name, arguments in (
        ("TestbenchBarrelMetadata", ("MosaixFixture", "XYZ")),
        ("DD4hep_ParametersPlugin", ("MosaixFixture", "layer_pattern: str=^layer0$")),
    ):
        plugin = ET.SubElement(plugins, "plugin", name=name)
        for value in arguments:
            ET.SubElement(plugin, "argument", value=value)
    ET.indent(root)
    return ET.ElementTree(root)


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

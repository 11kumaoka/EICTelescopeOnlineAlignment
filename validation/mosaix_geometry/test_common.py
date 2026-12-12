"""Exercise the shared MOSAIX API through geometry consumers' entry points."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import xml.etree.ElementTree as ET

from geometry.mosaix import DESCRIPTOR, READOUT, Geometry, decode, encode, load_config, volume_id
from geometry.placements import xml_number


class CommonGeometryTests(unittest.TestCase):
    def test_pixel_address_and_frames(self):
        geometry = Geometry()
        address = (5, 11, 155, 443)
        cell = encode(*address)
        self.assertEqual(decode(cell), address)
        self.assertEqual(volume_id(cell), encode(5, 11, 0, 0))
        self.assertEqual(geometry.layer_pose(5).translation, (500., 0., 0.))
        self.assertEqual(geometry.tile_pose(5, 11).translation, (500., -11.25, -5.5))
        for actual, expected in zip(geometry.pixel_global(*address), (500., -9.483, -0.8928)):
            self.assertAlmostEqual(actual, expected)
        with self.assertRaises(ValueError):
            geometry.pixel_local(156, 0)
        with self.assertRaises(ValueError):
            geometry.tile_pose(6, 0)
        with self.assertRaises(ValueError):
            volume_id(cell | (1 << 31))

    def test_shared_compact_and_opt_in_metadata(self):
        geometry = Geometry()
        with TemporaryDirectory() as directory:
            target = Path(directory) / "mosaix.xml"
            geometry.write_xml(target)
            root = ET.parse(target)
            detector = root.find(f"./detectors/detector[@readout='{READOUT}']")
            self.assertEqual(detector.attrib["type"], "DD4hep_SiTrackerBarrel")
            self.assertEqual(len(detector.findall("./layer")), 6)
            self.assertEqual(len(detector.findall("./module/module_component[@sensitive='true']")), 72)
            self.assertEqual(root.findtext("./readouts/readout/id"), DESCRIPTOR)
            self.assertEqual(root.findall("./plugins/plugin"), [])
            with self.assertRaises(FileExistsError):
                geometry.write_xml(target)
        acts = geometry.compact(acts_metadata=True)
        self.assertEqual([p.attrib["name"] for p in acts.findall("./plugins/plugin")],
                         ["TestbenchBarrelMetadata", "DD4hep_ParametersPlugin"])

    def test_configurable_tile_layout_dimensions_and_updates(self):
        config = load_config()
        spacing = config.pop("tile_spacing_mm")
        config["tile_poses"] = [
            {"center_mm": [(tile % 6 - 2.5) * spacing[0], (tile // 6 - 0.5) * spacing[1], 0.],
             "rotation_vector_rad": [0., 0., 0.]}
            for tile in range(12)
        ]
        config["pixel_pitch_mm"] = [0.02, 0.02]
        config["sensor_thickness_mm"] = 0.06
        config["updates"] = [{"3": {"translation_mm": [0.1, 0.1, 0.],
                                     "rotation_vector_rad": [0., 0., 0.]}}]
        geometry = Geometry(config, pose="corrected")
        config["layer_x_mm"][3] = 999
        self.assertEqual(geometry.layer_pose(3).translation, (400.1, 0.1, 0.))
        self.assertEqual(geometry.layer_pose(4).translation, (450., 0., 0.))
        self.assertEqual(geometry.pixel_local(0, 0), (-1.55, -4.43, 0.))
        component = geometry.compact().find("./detectors/detector/module/module_component")
        for key, expected in zip(("width", "length", "thickness"), (3.12, 8.88, 0.06)):
            self.assertAlmostEqual(xml_number(component.attrib[key], {}), expected)


if __name__ == "__main__":
    unittest.main()

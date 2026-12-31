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
        for actual, expected in zip(geometry.pixel_global(*address), (500., -13.017, -10.1072)):
            self.assertAlmostEqual(actual, expected)
        with self.assertRaises(ValueError):
            geometry.pixel_local(156, 0)
        with self.assertRaises(ValueError):
            geometry.tile_pose(6, 0)
        with self.assertRaises(ValueError):
            volume_id(cell | (1 << 31))

    def test_configured_layer_count(self):
        for n in range(4, 8):
            with self.subTest(n=n):
                config = dict(load_config(), layer_x_mm=[250 + 40*i for i in range(n)],
                              daq_planes=list(reversed(range(n))), flip_layers_x=[n-1],
                              updates=[{str(n-1): dict(translation_mm=[0.1, 0., 0.],
                                                       rotation_vector_rad=[0., 0., 0.])}])
                geo = Geometry(config, pose="corrected")
                self.assertEqual(geo.layer_count, n)
                self.assertAlmostEqual(geo.layer_pose(n-1).translation[0], 250 + 40*(n-1) + .1)
                cell = geo.encode(n-1, 11, 155, 443)
                self.assertEqual(geo.decode(cell), (n-1, 11, 155, 443))
                self.assertEqual(geo.volume_id(cell), encode(n-1, 11, 0, 0))
                tree = geo.compact(acts_metadata=True)
                self.assertEqual(len(tree.findall(".//module_component[@sensitive='true']")), 12*n)
                args = [node.get("value") for node in tree.findall("./plugins/plugin/argument")]
                self.assertIn(f"layer_pattern: str=^layer[0-{n-1}]$", args)
                with self.assertRaises(ValueError):
                    geo.encode(n, 0, 0, 0)
                with self.assertRaises(ValueError):
                    geo.decode(encode(0, 0, 0, 0) | n << 11)
                with self.assertRaises(ValueError):
                    Geometry(dict(config, daq_planes=list(range(n-1))))
                with self.assertRaises(ValueError):
                    Geometry(dict(config, flip_layers_x=[n]))
                with self.assertRaises(ValueError):
                    Geometry(dict(config, updates=[{str(n): config["updates"][0][str(n-1)]}]))
        for invalid in (None, [], [250, 300, 350], [250 + 40*i for i in range(8)]):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "layer_x_mm"):
                Geometry(dict(load_config(), layer_x_mm=invalid))

    def test_passive_plane_is_not_an_extra_tracking_layer(self):
        config = dict(load_config(), layer_x_mm=[250, 300, 350, 400, 450], passive_plane05_x_mm=500)
        tree = Geometry(config).compact(acts_metadata=True)
        self.assertEqual(len(tree.findall(".//module_component[@sensitive='true']")), 60)
        self.assertEqual(len(tree.findall(".//module_component[@sensitive='false']")), 12)
        self.assertIn("layer_pattern: str=^layer[0-4]$",
                      [node.get("value") for node in tree.findall("./plugins/plugin/argument")])

    def test_standard_and_legacy_rows(self):
        standard = Geometry()
        config = standard.config
        self.assertIn("tile_poses", config)
        self.assertNotIn("tile_row_orientation", config)
        config.pop("tile_poses")
        config["tile_spacing_mm"] = [4.5, 11.0]
        legacy = Geometry(config)
        explicit = Geometry(dict(config, tile_row_orientation="alternating"))
        uniform = Geometry(dict(config, tile_row_orientation="uniform"))
        self.assertEqual(ET.tostring(legacy.compact().getroot()), ET.tostring(explicit.compact().getroot()))
        for layer in range(6):
            for tile in range(12):
                self.assertEqual(standard.tile_pose(layer, tile).translation,
                                 legacy.tile_pose(layer, tile).translation)
                for col, row in ((0, 0), (155, 443), (39, 237)):
                    # Preserve both historical configurations. The standard now
                    # unifies columns and reverses rows only for the first bank.
                    old_uniform = uniform.pixel_global(layer, tile, col, row)
                    old_legacy = legacy.pixel_global(layer, tile, col, 443-row if tile % 2 else row)
                    for actual, expected in zip(old_uniform, old_legacy):
                        self.assertAlmostEqual(actual, expected)
                    point = standard.pixel_global(layer, tile, col, row)
                    old = uniform.pixel_global(layer, tile, 155-col if tile % 2 else col,
                                               443-row if tile < 6 else row)
                    for actual, expected in zip(point, old):
                        self.assertAlmostEqual(actual, expected)
                self.assertAlmostEqual(standard.pixel_global(layer, tile, 0, 0)[2],
                                       0.8928 if tile < 6 else -0.8928)
                self.assertAlmostEqual(standard.pixel_global(layer, tile, 1, 0)[1] -
                                       standard.pixel_global(layer, tile, 0, 0)[1], -0.0228)
        standard.compact(acts_metadata=True)
        with self.assertRaisesRegex(ValueError, "tile_row_orientation"):
            Geometry(dict(config, tile_row_orientation="unknown"))

    def test_flip_layers_before_alignment(self):
        config = load_config()
        base = Geometry(config)
        empty = Geometry(dict(config, flip_layers_x=[]))
        self.assertEqual(ET.tostring(base.compact().getroot()), ET.tostring(empty.compact().getroot()))
        config["flip_layers_x"] = [0, 5, 0]
        config["updates"] = [{"5": {"translation_mm": [0.1, 0.2, 0.3],
                                    "rotation_vector_rad": [0., 0., 0.]}}]
        flipped = Geometry(config)
        for layer in range(6):
            sign = -1 if layer in (0, 5) else 1
            center = base.layer_pose(layer).translation
            self.assertEqual(flipped.layer_pose(layer).translation, center)
            for tile in range(12):
                before = base.tile_pose(layer, tile)
                after = flipped.tile_pose(layer, tile)
                for i, factor in enumerate((sign, sign, 1)):
                    self.assertAlmostEqual(after.translation[i] - center[i],
                                           factor * (before.translation[i] - center[i]))
                    for a, b in zip(after.rotation[i], before.rotation[i]):
                        self.assertAlmostEqual(a, factor * b)
        corrected = Geometry(config, pose="corrected")
        for a, b in zip(corrected.pixel_global(5, 11, 155, 443), (500.1, 13.217, -9.8072)):
            self.assertAlmostEqual(a, b)

    def test_tile_row_flip(self):
        config = dict(load_config(), flip_layers_x=[3])
        base = Geometry(config)
        flipped = Geometry(dict(config, flip_tile_row_layers=[1, 3]))
        for layer in (0, 1, 3):
            self.assertEqual(flipped.layer_pose(layer), base.layer_pose(layer))
            for tile in range(12):
                self.assertEqual(flipped.tile_pose(layer, tile).translation,
                                 base.tile_pose(layer, tile).translation)
                for row in (0, 123, 443):
                    expected = base.pixel_global(layer, tile, 39, 443 - row if layer in (1, 3) else row)
                    actual = flipped.pixel_global(layer, tile, 39, row)
                    for a, b in zip(actual, expected):
                        self.assertAlmostEqual(a, b)

    def test_invalid_flip_layers(self):
        for invalid in (None, 3, "3", [True], [1.0], ["2"], [-1], [0, 6]):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "flip_layers_x"):
                Geometry(dict(load_config(), flip_layers_x=invalid))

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
        for tile in config["tile_poses"]:
            tile["rotation_vector_rad"] = [0., 0., 0.]
        config["pixel_pitch_mm"] = [0.02, 0.02]
        config["sensor_thickness_mm"] = 0.06
        config["updates"] = [{"3": {"translation_mm": [0.1, 0.1, 0.],
                                     "rotation_vector_rad": [0., 0., 0.]}}]
        geometry = Geometry(config, pose="corrected")
        # Explicit poses keep the identity rotation even on an odd tile.
        self.assertEqual(geometry.tile_pose(0, 1).rotation, geometry.layer_pose(0).rotation)
        config["layer_x_mm"][3] = 999
        self.assertEqual(geometry.layer_pose(3).translation, (400.1, 0.1, 0.))
        self.assertEqual(geometry.layer_pose(4).translation, (450., 0., 0.))
        self.assertEqual(geometry.pixel_local(0, 0), (-1.55, -4.43, 0.))
        component = geometry.compact().find("./detectors/detector/module/module_component")
        for key, expected in zip(("width", "length", "thickness"), (3.12, 8.88, 0.06)):
            self.assertAlmostEqual(xml_number(component.attrib[key], {}), expected)


if __name__ == "__main__":
    unittest.main()

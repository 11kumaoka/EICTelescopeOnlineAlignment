"""Host checks for the six-plane inputs and logical CellID contract."""
import copy
import unittest

from geometry.placements import xml_number
from geometry.transforms import RigidTransform, axis_rotation, multiply
from validation.mosaix_geometry import cellid_six
from validation.mosaix_geometry.compare import close, frame
from validation.mosaix_geometry.fixture_six import (
    DEFAULT_CONFIG, load_config, layer_frame, materialize, pose_frames,
)


class FixtureSixTest(unittest.TestCase):
    def setUp(self):
        self.config = load_config(DEFAULT_CONFIG)

    def test_all_xml_poses_round_trip(self):
        self.check_xml_poses(self.config)
        self.check_xml_poses(dict(self.config, flip_layers_x=[1, 3, 5]))

    def check_xml_poses(self, config):
        for name, frames in pose_frames(config).items():
            tree, expected = materialize(config, name, frames)
            modules = tree.findall("./detectors/detector[@name='MosaixFixture']/module")
            self.assertEqual(len(modules), 6)
            for layer, module in enumerate(modules):
                prefix = layer_frame(config["layer_x_mm"][layer], layer)
                components = module.findall("module_component")
                self.assertEqual(len(components), 12)
                for tile, component in enumerate(components):
                    position = [xml_number(component.find("position").get(axis), {}) for axis in "xyz"]
                    x, y, z = [xml_number(component.find("rotation").get(axis), {}) for axis in "xyz"]
                    axes = multiply(axis_rotation("x", x),
                                    multiply(axis_rotation("y", y), axis_rotation("z", z)))
                    observed = prefix @ RigidTransform(axes, position, parent=f"layer{layer}")
                    close(observed, frame(expected[12 * layer + tile]))

    def test_unselected_layers_are_unchanged_and_repeated_update_is_ordered(self):
        poses = pose_frames(self.config)
        for initial, output, updates in zip(("nominal", "corrected"), ("corrected", "repeated"),
                                            self.config["updates"]):
            for layer, change in updates.items():
                before = poses[initial][int(layer)]
                after = poses[output][int(layer)]
                for moved, old, shift in zip(after.translation, before.translation, change["translation_mm"]):
                    self.assertAlmostEqual(moved, old + shift, places=10)
        for layer in (0, 2, 3, 5):
            self.assertEqual(poses["nominal"][layer], poses["corrected"][layer])
            self.assertEqual(poses["nominal"][layer], poses["repeated"][layer])
        reversed_order = copy.deepcopy(self.config)
        reversed_order["updates"].reverse()
        self.assertNotEqual(poses["repeated"][1].rotation, pose_frames(reversed_order)["repeated"][1].rotation)

    def test_preflight_rejects_oversized_update(self):
        self.config["updates"][0]["1"]["translation_mm"] = [3., 0., 0.]
        frame = pose_frames(self.config)["corrected"]
        with self.assertRaisesRegex(ValueError, "exceeds Air module containment"):
            materialize(self.config, "corrected", frame)

    def test_preflight_rejects_layer_overlap(self):
        self.config["layer_x_mm"][1] = 255.
        frame = pose_frames(self.config)["nominal"]
        with self.assertRaisesRegex(ValueError, "overlapping neighbouring Layer"):
            materialize(self.config, "nominal", frame)


class CellIdSixTest(unittest.TestCase):
    def test_descriptor_boundaries(self):
        self.assertEqual(cellid_six.encode(0, 0, 0, 0), 8519881)
        self.assertEqual(cellid_six.decode(cellid_six.encode(5, 11, 155, 443)),
                         (5, 11, 155, 443))

    def test_encoder_rejects_invalid_coordinates(self):
        for coordinate, upper_bound in enumerate((6, 12, 156, 444)):
            for invalid in (-1, upper_bound, True, 1.0):
                values = [0, 0, 0, 0]
                values[coordinate] = invalid
                with self.subTest(values=values), self.assertRaises(ValueError):
                    cellid_six.encode(*values)

    def test_decoder_rejects_invalid_codes(self):
        base = cellid_six.encode(0, 0, 0, 0)
        invalid_codes = [
            -1, True, base | (6 << 11), base & ~(0xF << 23),
            base | (13 << 23), base | (156 << 32), base | (444 << 40),
            base ^ 1, base | (1 << 8), base ^ (1 << 17), base | (1 << 27), base | (1 << 49),
        ]
        for invalid in invalid_codes:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                cellid_six.decode(invalid)

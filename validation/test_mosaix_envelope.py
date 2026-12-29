"""Air-volume sizing for coarse alignment does not change a pixel address or pose."""
from copy import deepcopy
from unittest import TestCase

from calibration.alignment.mosaix_envelope import fit_air_envelope
from geometry.mosaix import Geometry, load_config


def layout(y=0., z=0., roll=0.):
    cfg = load_config()
    cfg.update(layer_x_mm=[250, 280, 315, 375, 415, 450], passive_plane05_x_mm=500,
               daq_planes=[1, 0, 2, 6, 3, 4], flip_layers_x=[3],
               updates=[{"3": dict(translation_mm=[0., y, z], rotation_vector_rad=[roll, 0., 0.])}])
    return cfg


class EnvelopeTest(TestCase):
    def test_no_change_when_already_contained(self):
        cfg = layout(1., -1., .005)
        self.assertEqual(fit_air_envelope(cfg), cfg)
        self.assertEqual(fit_air_envelope(load_config())["updates"], [{}])

    def test_centimetre_offsets_and_roll_preserve_all_poses(self):
        cfg = layout(50., -50., .04)
        original = deepcopy(cfg)
        before = Geometry(cfg, pose="corrected")
        with self.assertRaisesRegex(ValueError, "Air module"):
            before.compact(acts_metadata=True)
        enlarged = fit_air_envelope(cfg)
        self.assertEqual(cfg, original)
        self.assertEqual(fit_air_envelope(enlarged), enlarged)
        after = Geometry(enlarged, pose="corrected")
        root = after.compact(acts_metadata=True).getroot()
        self.assertEqual(len(root.findall(".//barrel_envelope")), 7)
        self.assertGreater(enlarged["tube_radial_margins_mm"][1], 7)
        self.assertGreater(enlarged["tube_length_mm"], 100)
        self.assertEqual(enlarged["tube_radial_margins_mm"][0], 5)
        self.assertEqual(enlarged["module_size_mm"][2], 2)
        for i in range(6):
            for j in range(12):
                self.assertEqual(before.tile_pose(i, j), after.tile_pose(i, j))
                self.assertEqual(before.pixel_global(i, j, 155, 443), after.pixel_global(i, j, 155, 443))

    def test_only_enlarge_required_dimensions(self):
        cfg = layout(-20., 0.)
        actual = fit_air_envelope(cfg)
        self.assertGreater(actual["module_size_mm"][0], cfg["module_size_mm"][0])
        self.assertEqual(actual["module_size_mm"][1:], cfg["module_size_mm"][1:])
        for key in ("tube_radial_margins_mm", "tube_length_mm"):
            self.assertEqual(actual[key], cfg[key])

    def test_unphysical_placements_fail(self):
        cases = [
            (layout(50.01, 0.), "50 mm"),
            (dict(layout(50., 0.), passive_plane05_x_mm=463.), "overlapping"),
            (dict(layout(), passive_plane05_x_mm=999.), "World"),
            (dict(layout(), layer_x_mm=[250, 280, 375, 315, 415, 450]), "overlapping"),
            (dict(layout(), updates=[{}, {}]), "single"),
            (dict(layout(), updates=None), "ordered list"),
        ]
        for cfg, reason in cases:
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                fit_air_envelope(cfg)

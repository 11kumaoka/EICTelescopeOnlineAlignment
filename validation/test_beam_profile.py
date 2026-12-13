"""Statistical and deterministic checks for the geometry-independent beam."""

import json
import math
import statistics
import unittest

from simulation.beam_profile import (BeamProfile, KEK_PROFILE, generate_primaries,
                                     load_beam_profile, loads_beam_profile)


def _dot(a, b):
    return math.fsum(x * y for x, y in zip(a, b))


class BeamProfileTests(unittest.TestCase):
    def setUp(self):
        self.preset = load_beam_profile(KEK_PROFILE)
        self.config = self.preset.to_mapping()

    def profile(self, **changes):
        config = {**self.config, **changes}
        # Use the configured species' own default mass when changing species.
        if 'particle' in changes and 'mass_gev' not in changes:
            config.pop('mass_gev')
        return BeamProfile.from_mapping(config)

    def assert_gaussian_statistics(self, samples, mean, sigma):
        count = len(samples)
        self.assertAlmostEqual(statistics.mean(samples), mean, delta=5 * sigma / math.sqrt(count))
        self.assertAlmostEqual(statistics.stdev(samples), sigma,
                               delta=5 * sigma / math.sqrt(2 * (count - 1)))

    def test_kek_electron_and_provisional_radial_coordinates(self):
        count = 12_000
        primaries = list(generate_primaries(self.preset, count))
        self.assertEqual(len(primaries), count)
        self.assertEqual(self.preset.particle, 'e-')
        self.assertEqual(self.preset.seed, 12345)
        for primary in primaries:
            self.assertEqual(primary.pdg_id, 11)
            self.assertEqual(primary.mass_gev, 0.00051099895)
            self.assertEqual(primary.position_mm[0], 249.0)
            self.assertEqual(primary.momentum_gev, (2.0, 0.0, 0.0))
            self.assertAlmostEqual(primary.energy_gev, math.hypot(2.0, primary.mass_gev))
        self.assert_gaussian_statistics([p.position_mm[1] for p in primaries], 0.0, 11.1)
        self.assert_gaussian_statistics([p.position_mm[2] for p in primaries], 0.0, 4.9)

    def test_correlated_phase_space_and_momentum_in_a_rotated_frame(self):
        correlations = ((1, .2, .4, 0), (.2, 1, 0, -.5), (.4, 0, 1, .15), (0, -.5, .15, 1))
        profile = self.profile(particle='mu+', pdg_id=-13, momentum_gev=3.5,
                               relative_momentum_spread=.06, center_mm=(2, -3), sigma_mm=(4, 5),
                               mean_angle_mrad=(8, -6), sigma_angle_mrad=(2, 3),
                               correlation=correlations, origin_mm=(-10, 20, 30),
                               forward=(0, 3, 4), horizontal=(2, 3, 4))
        for axis, expected in ((profile.forward_axis, (0.0, 0.6, 0.8)),
                               (profile.horizontal_axis, (1.0, 0.0, 0.0)),
                               (profile.vertical_axis, (0.0, 0.8, -0.6))):
            for component, target in zip(axis, expected):
                self.assertAlmostEqual(component, target, delta=1e-14)
        phase_columns = [[], [], [], []]
        magnitudes = []
        for primary in generate_primaries(profile, 18_000):
            self.assertEqual(primary.pdg_id, -13)
            self.assertEqual(primary.mass_gev, 0.1056583755)
            offset = [value - origin for value, origin in zip(primary.position_mm, profile.origin_mm)]
            momentum = primary.momentum_gev
            p_forward = _dot(momentum, profile.forward_axis)
            self.assertAlmostEqual(_dot(offset, profile.forward_axis), 0.0, delta=1e-12)
            self.assertGreater(p_forward, 0)
            phase = (_dot(offset, profile.horizontal_axis), _dot(offset, profile.vertical_axis),
                     1000 * math.atan2(_dot(momentum, profile.horizontal_axis), p_forward),
                     1000 * math.atan2(_dot(momentum, profile.vertical_axis), p_forward))
            for column, value in zip(phase_columns, phase):
                column.append(value)
            magnitudes.append(math.hypot(*momentum))
        self.assert_gaussian_statistics(magnitudes, 3.5, 3.5 * .06)
        for column, mean, sigma in zip(phase_columns, (2, -3, 8, -6), (4, 5, 2, 3)):
            self.assert_gaussian_statistics(column, mean, sigma)
        for i, a in enumerate(phase_columns):
            for j in range(i):
                b = phase_columns[j]
                mean_a, mean_b = statistics.mean(a), statistics.mean(b)
                covariance = math.fsum((x - mean_a) * (y - mean_b) for x, y in zip(a, b)) / (len(a) - 1)
                observed = covariance / (statistics.stdev(a) * statistics.stdev(b))
                with self.subTest(pair=(i, j)):
                    self.assertAlmostEqual(math.atanh(observed), math.atanh(correlations[i][j]),
                                           delta=5 / math.sqrt(len(a) - 3))

    def test_singular_phase_space_and_zero_width_coordinates(self):
        profile = self.profile(center_mm=(0, 2), sigma_mm=(2, 0),
                               mean_angle_mrad=(3, -4), sigma_angle_mrad=(1, 0),
                               correlation=((1, 0, -1, 0), (0, 1, 0, 0),
                                            (-1, 0, 1, 0), (0, 0, 0, 1)))
        for primary in generate_primaries(profile, 100):
            p_longitudinal, p_horizontal, p_vertical = primary.momentum_gev
            self.assertEqual(primary.position_mm[2], 2)
            horizontal_angle = 1000 * math.atan2(p_horizontal, p_longitudinal)
            vertical_angle = 1000 * math.atan2(p_vertical, p_longitudinal)
            self.assertAlmostEqual(horizontal_angle, 3 - primary.position_mm[1] / 2)
            self.assertAlmostEqual(vertical_angle, -4)

        point = self.profile(sigma_mm=(0, 0), center_mm=(-8, 4), forward=(1e308, 0, 0),
                             horizontal=(1e308, 1e308, 0))
        events = list(generate_primaries(point, 3))
        self.assertEqual(events[0].position_mm, (249.0, -8.0, 4.0))
        self.assertEqual(events, [events[0]] * 3)

    def test_momentum_draws_are_conditioned_on_positivity(self):
        profile = self.profile(relative_momentum_spread=1)
        magnitudes = [math.hypot(*p.momentum_gev) for p in generate_primaries(profile, 12_000)]
        self.assertTrue(all(p > 0 for p in magnitudes))
        # This cut is at minus one standard deviation in the underlying normal.
        standardized_mean = math.exp(-0.5) / (math.sqrt(2 * math.pi) * (1 + math.erf(1 / math.sqrt(2))) / 2)
        truncated_mean = 2 * (1 + standardized_mean)
        truncated_sigma = 2 * math.sqrt(1 - standardized_mean - standardized_mean**2)
        self.assertAlmostEqual(statistics.mean(magnitudes), truncated_mean,
                               delta=5 * truncated_sigma / math.sqrt(len(magnitudes)))

    def test_large_angular_widths_generate_forward_primaries(self):
        profile = self.profile(mean_angle_mrad=(1000, -800), sigma_angle_mrad=(2000, 2000))
        primaries = list(generate_primaries(profile, 500))
        self.assertTrue(all(p.momentum_gev[0] > 0 for p in primaries))
        self.assertTrue(all(math.isclose(math.hypot(*p.momentum_gev), 2) for p in primaries))

    def test_species_and_json_round_trip(self):
        gamma = self.profile(particle='gamma', pdg_id=22)
        deuteron = self.profile(particle='deuteron', pdg_id=1000010020, mass_gev=1.87561294257)
        for profile, expected_pdg in ((gamma, 22), (deuteron, 1000010020)):
            with self.subTest(particle=profile.particle):
                parsed = loads_beam_profile(json.dumps(profile.to_mapping()).encode())
                self.assertEqual(parsed, profile)
                primary = next(generate_primaries(profile, 1))
                self.assertEqual(primary.pdg_id, expected_pdg)
                self.assertEqual(primary.mass_gev, profile.mass_gev)
                self.assertAlmostEqual(primary.energy_gev, math.hypot(2, profile.mass_gev))

    def test_seed_controls_repeatability(self):
        profile = self.profile(relative_momentum_spread=.05, sigma_angle_mrad=(2, 3))
        first = list(generate_primaries(profile, 32))
        self.assertEqual(first, list(generate_primaries(profile, 32)))
        changed = BeamProfile.from_mapping({**profile.to_mapping(), 'seed': profile.seed + 1})
        second = list(generate_primaries(changed, 32))
        self.assertNotEqual([p.position_mm for p in first], [p.position_mm for p in second])
        self.assertNotEqual([p.momentum_gev for p in first], [p.momentum_gev for p in second])

    def test_invalid_configurations(self):
        indefinite = ((1, .9, .9, 0), (.9, 1, -.9, 0), (.9, -.9, 1, 0), (0, 0, 0, 1))
        asymmetric = ((1, .1, 0, 0), (.2, 1, 0, 0), (0, 0, 1, 0), (0, 0, 0, 1))
        zero_width_correlation = ((1, 0, .2, 0), (0, 1, 0, 0), (.2, 0, 1, 0), (0, 0, 0, 1))
        invalid = (
            {'schema': 'unknown'}, {'sigma_x': 0}, {'momentum_gev': 0}, {'momentum_gev': -1},
            {'momentum_gev': '2'}, {'relative_momentum_spread': -.1}, {'relative_momentum_spread': 1e308},
            {'center_mm': (0, math.nan)}, {'sigma_mm': (-1, 1)}, {'sigma_mm': (1,)},
            {'mean_angle_mrad': (2000, 0)}, {'sigma_angle_mrad': (-2, 0)}, {'origin_mm': (1, 2, math.inf)},
            {'pdg_id': -11}, {'pdg_id': True}, {'pdg_id': 0}, {'mass_gev': 2},
            {'particle': ''}, {'particle': 'custom', 'pdg_id': 12345},
            {'particle': 'custom', 'pdg_id': 12345, 'mass_gev': -1},
            {'forward': (0, 0, 0)}, {'horizontal': (2, 0, 0)}, {'seed': True}, {'seed': -1},
            {'correlation': ()}, {'correlation': asymmetric}, {'correlation': zero_width_correlation},
            {'correlation': indefinite, 'sigma_angle_mrad': (1, 1)},
        )
        for changes in invalid:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.profile(**changes)
        with self.assertRaisesRegex(ValueError, 'missing'):
            BeamProfile.from_mapping({key: value for key, value in self.config.items() if key != 'seed'})
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            loads_beam_profile('{"schema":"beam-profile-v1","seed":123,"seed":456}')
        for literal in ('NaN', 'Infinity', '-Infinity', '1e309'):
            with self.subTest(literal=literal), self.assertRaisesRegex(ValueError, 'finite'):
                loads_beam_profile(KEK_PROFILE.read_text().replace('"momentum_gev": 2.0',
                                                                  f'"momentum_gev": {literal}'))
        for count in (-1, 1.5, True):
            with self.subTest(count=count), self.assertRaises(ValueError):
                list(generate_primaries(self.preset, count))


if __name__ == '__main__':
    unittest.main()

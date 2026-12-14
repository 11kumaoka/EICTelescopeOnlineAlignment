"""Composer timing adapter conformance to the frozen offline reference."""

import copy
import hashlib
import json
from pathlib import Path
import unittest

from simulation._timing_reference.timing_model import simulate
from simulation.timeframe_timing import DEFAULT_CONFIG, INT64_MAX, TimingCursor, TimingPlan


VENDOR = Path(__file__).resolve().parents[1] / 'simulation/_timing_reference'
REFERENCE_CONFIG = VENDOR / 'configs/timing_assumed.json'


def fast_config():
    config = json.loads(REFERENCE_CONFIG.read_text())
    config.update(frame_count=4, physics_triggers=[], sensors=config['sensors'][:1])
    config['board'].update(nominal_hz=10**12, width_bits=3, period_ticks=3,
                           periodic_counter_bits=2, physics_counter_bits=2)
    config['sensors'][0].update(nominal_hz=10**12, width_bits=3, sync_period_ticks=3,
                                window_counter_bits=1, trigger_counter_bits=1)
    return config


def collect(plan, checkpoints):
    cursor = TimingCursor(plan)
    observations = {source: [] for source in plan.source_ids}
    truth = []
    for time in checkpoints:
        for record, label in cursor.advance_through(time):
            if record is not None:
                observations[record['source_id']].append(record)
            truth.append(label)
    return observations, truth


class TimingAdapterTests(unittest.TestCase):
    def test_reference_source_hashes(self):
        files = {
            'timing_model.py': 'c01384121686bc6bd08adfcdff32dea267bc9514beae298a17cfc08f166b3691',
            'configs/timing_assumed.json': '81d4923283d5b99f4e22f82a377fa58fc541c5df7515f7fe7d05d4c3a1a874ec',
            'tests/test_timing_model.py': 'ba48a895cdd8453814517fa9351d8f6e218cb50700925292bb769425e0e06f36',
            'docs/timing-model.md': '576efcac7b372cbf4b2a583ca06d0240b5afe28a3972aa56cf641b7834e5cf97',
        }
        for name, expected in files.items():
            with self.subTest(name=name):
                self.assertEqual(hashlib.sha256((VENDOR / name).read_bytes()).hexdigest(), expected)

    def test_assumed_reference_matches_every_observation_and_truth_row(self):
        config = json.loads(REFERENCE_CONFIG.read_text())
        plan = TimingPlan(config)
        expected = simulate(config)
        self.assertEqual(plan.stop_ps, expected.manifest['truth_only_run_extent_ps'][1])
        self.assertEqual(collect(plan, [plan.stop_ps]), (expected.observations, expected.truth))
        self.assertEqual(collect(plan, [0, 777_777_777, 1_000_000_000, plan.stop_ps]),
                         (expected.observations, expected.truth))

    def test_counter_rollover_reset_pulse_loss_and_ties_match_reference(self):
        config = fast_config()
        config['board'].update(initial_counter=7, counter_resets=[{'time_ps': 0, 'value': 7}])
        config['sensors'][0].update(initial_counter=6, missed_periodic_ids=[1],
                                    counter_resets=[{'time_ps': 0, 'value': 6},
                                                    {'time_ps': 6, 'value': 7}])
        config['physics_triggers'] = [
            {'time_ps': 6, 'pattern': 9}, {'time_ps': 0, 'pattern': 2},
            {'time_ps': 6, 'pattern': 1}, {'time_ps': 8, 'pattern': 7},
        ]
        plan = TimingPlan(config)
        observed, truth = collect(plan, range(plan.stop_ps + 1))
        expected = simulate(config)
        self.assertEqual((observed, truth), (expected.observations, expected.truth))
        self.assertEqual([event['kind'] for event in truth if event['truth_time_ps'] == 6],
                         ['counter_reset', 'periodic_trigger', 'periodic_trigger',
                          'sync_boundary', 'physics_trigger', 'physics_trigger'])
        pulses = [row for row in observed['layer0'] if row['kind'] == 'periodic_trigger']
        self.assertEqual([row['local_trigger_count'] for row in pulses], [1, 0, 1, 0])
        self.assertTrue(all('board_periodic_id' not in row and 'periodic_id' not in row for row in pulses))
        self.assertFalse(any(row['kind'] == 'counter_reset' for row in observed['layer0']))
        self.assertTrue(any(row['true_wrap_count'] > 0 for row in truth))

    def test_no_physics_input_preserves_periodic_observations(self):
        config = json.loads(DEFAULT_CONFIG.read_text())
        plan = TimingPlan(config, 2_000_000_000)
        observations, _ = collect(plan, [plan.stop_ps])
        self.assertEqual(plan.sensor_ids, ('layer0', 'layer1', 'layer2', 'layer3', 'layer4'))
        for rows in observations.values():
            self.assertEqual(sum(row['kind'] == 'periodic_trigger' for row in rows), 3)
            self.assertFalse(any(row['kind'] == 'physics_trigger' for row in rows))
        for row in plan.acquisition_config()['sources']:
            self.assertFalse({'drift_ppb', 'phase_ps', 'sync_phase_ticks', 'initial_counter',
                              'counter_resets', 'missed_periodic_ids'} & row.keys())

    def test_board_drift_and_composer_extent_are_independent(self):
        config = fast_config()
        config['board'].update(period_ticks=10, drift_ppb=100_000_000)
        plan = TimingPlan(config, 24)
        _, truth = collect(plan, [10, 20, 24])
        periods = [row['truth_time_ps'] for row in truth
                   if row['kind'] == 'periodic_trigger' and row['source_id'] == plan.board_id]
        self.assertEqual(periods, [0, 10, 19])
        self.assertNotEqual(periods, [0, 10, 20])
        self.assertTrue(all(row['truth_time_ps'] <= 24 for row in truth))

    def test_endpoints_are_half_open_and_partial_start_is_preserved(self):
        config = fast_config()
        config['sensors'][0].update(nominal_hz=1_500_000_000_000, phase_ps=1, sync_phase_ticks=1)
        plan = TimingPlan(config, 3)
        initial = plan.window_for('layer0', 0)
        self.assertEqual((initial.index, initial.start_ps, initial.end_ps), (0, 0, 2))
        self.assertTrue(initial.partial_at_start)
        self.assertFalse(initial.partial_at_end)
        self.assertEqual(plan.window_for('layer0', 1), initial)
        final = plan.window_for('layer0', 2)
        self.assertEqual((final.index, final.start_ps, final.end_ps), (1, 2, 4))
        self.assertFalse(final.partial_at_start)
        self.assertTrue(final.partial_at_end)
        cursor = TimingCursor(plan)
        events = list(cursor.advance_through(2))
        self.assertEqual([row['truth_time_ps'] for _, row in events if row['kind'] == 'sync_boundary'], [2])
        with self.assertRaisesRegex(ValueError, 'complete window'):
            cursor.data_record(initial)
        with self.assertRaisesRegex(ValueError, 'timing run end'):
            plan.window_for('layer0', 3)

    def test_data_sequences_follow_ties_and_keep_physical_window_identity(self):
        config = fast_config()
        config['sensors'][0]['counter_resets'] = [{'time_ps': 1, 'value': 3},
                                                  {'time_ps': 3, 'value': 7}]
        plan = TimingPlan(config)
        cursor = TimingCursor(plan)
        first = plan.window_for('layer0', 0)
        self.assertEqual(first, plan.window_for('layer0', 1))
        self.assertEqual(first, plan.window_for('layer0', 2))
        first_rows = [record for record, _ in cursor.advance_through(3)
                      if record is not None and record['source_id'] == 'layer0']
        first_pixel, second_pixel = cursor.data_record(first), cursor.data_record(first)
        self.assertEqual([record['sequence'] for record in (*first_rows, first_pixel, second_pixel)],
                         list(range(6)))
        self.assertEqual(first_rows[-1]['kind'], 'sync_boundary')
        self.assertEqual(first_pixel['local_sync_count'], 0)
        self.assertEqual(first_rows[-1]['local_sync_count'], 1)
        self.assertEqual(first_pixel['clock_counter'], 7)
        self.assertEqual(first_pixel['local_trigger_count'], 0)
        self.assertEqual(first_pixel['kind'], 'pixel_data')
        later = plan.window_for('layer0', 7)
        list(cursor.advance_through(later.end_ps))
        self.assertNotEqual(first.index, later.index)
        self.assertEqual(first_pixel['local_sync_count'], cursor.data_record(later)['local_sync_count'])
        with self.assertRaisesRegex(ValueError, 'backward'):
            list(cursor.advance_through(first.end_ps))

    def test_observed_reset_latches_the_counter_on_the_same_edge(self):
        config = fast_config()
        sensor = config['sensors'][0]
        sensor.update(initial_counter=7, counter_resets=[{'time_ps': 3, 'value': 5}])
        cursor = TimingCursor(TimingPlan(config), observe_resets=True)
        observations = [record for record, _ in cursor.advance_through(3)
                        if record is not None and record['source_id'] == 'layer0']
        reset = next(row for row in observations if row['kind'] == 'counter_reset')
        self.assertEqual((reset['previous_clock_counter'], reset['clock_counter']), (2, 5))
        self.assertEqual(observations[-1]['clock_counter'], 5)
        self.assertLess(reset['sequence'], observations[-1]['sequence'])
        self.assertNotIn('time_ps', reset)

    def test_large_schedule_can_be_traversed_incrementally(self):
        config = fast_config()
        config['board']['period_ticks'] = 1
        config['sensors'][0]['sync_period_ticks'] = 1
        plan = TimingPlan(config, INT64_MAX)
        cursor = TimingCursor(plan)
        self.assertEqual(len(list(cursor.advance_through(2))), 10)
        self.assertEqual(plan.window_for('layer0', INT64_MAX - 1).end_ps, INT64_MAX)

    def test_invalid_schema_faults_and_overflow_are_rejected(self):
        baseline = fast_config()
        for target, fields in (
            ('board', {'periodic_reset_timestamp': True}),
            ('board', {'counter_resets': [{'time_ps': 1, 'counter': 'window'}]}),
            ('board', {'phase_ps': INT64_MAX}),
            ('board', {'nominal_hz': True}),
            ('sensor', {'missed_periodic_ids': [1, 1]}),
            ('sensor', {'counter_resets': [{'time_ps': INT64_MAX + 1}]}),
            ('sensor', {'trigger_counter_bits': 65}),
        ):
            with self.subTest(target=target, fields=fields):
                config = copy.deepcopy(baseline)
                clock = config['board'] if target == 'board' else config['sensors'][0]
                clock.update(fields)
                with self.assertRaises(ValueError):
                    TimingPlan(config)
        with self.assertRaisesRegex(ValueError, 'int64'):
            TimingPlan(baseline, INT64_MAX + 1)
        with self.assertRaisesRegex(ValueError, 'window end'):
            TimingPlan(baseline, INT64_MAX)


if __name__ == '__main__':
    unittest.main()

"""Contract tests for the offline clock model, independent of any wire format."""

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from timing_model import ClockDomain, CounterReset, simulate, write_run  # noqa: E402


def config():
    with (ROOT / "configs" / "timing_assumed.json").open() as handle:
        value = json.load(handle)
    value["sensors"] = value["sensors"][:1]
    value["frame_count"] = 2
    value["physics_triggers"] = []
    return value


class ClockTests(unittest.TestCase):
    def test_rollover_retains_monotonic_oscillator(self):
        clock = ClockDomain(1_000_000_000_000, 3, initial_counter=6)
        readings = [clock.sample(t) for t in range(4)]
        self.assertEqual([r.raw_counter for r in readings], [6, 7, 0, 1])
        self.assertEqual([r.true_wrap_count for r in readings], [0, 0, 1, 1])
        self.assertEqual([r.true_counter_epoch for r in readings], [0, 0, 0, 0])
        self.assertEqual(clock.oscillator_ticks(3), 3)

    def test_identical_raw_values_can_mean_wrap_or_reset(self):
        wrap = ClockDomain(1_000_000_000_000, 3, initial_counter=6)
        reset = ClockDomain(1_000_000_000_000, 3, initial_counter=6,
                            resets=(CounterReset(2, 0),))
        self.assertEqual([wrap.sample(t).raw_counter for t in range(4)],
                         [reset.sample(t).raw_counter for t in range(4)])
        self.assertEqual((wrap.sample(2).true_wrap_count,
                          wrap.sample(2).true_counter_epoch), (1, 0))
        self.assertEqual((reset.sample(2).true_wrap_count,
                          reset.sample(2).true_counter_epoch), (0, 1))

    def test_counter_reset_preserves_oscillator_phase(self):
        clock = ClockDomain(500_000_000_000, 8,
                            resets=(CounterReset(3, 7),))
        self.assertEqual([clock.sample(t).raw_counter for t in (2, 3, 4, 5, 6)],
                         [1, 7, 8, 8, 9])
        self.assertEqual(clock.time_of_elapsed_tick(2), 4)

    def test_split_sampling_has_no_chunk_reset(self):
        clock = ClockDomain(40_000_000, 12, drift_ppb=1234, phase_ps=7911,
                            initial_counter=45,
                            resets=(CounterReset(200_000_000, 100),))
        times = [i * 12_345_678 for i in range(40)]
        full = [clock.sample(t) for t in times]
        split = ([clock.sample(t) for t in times[:13]] +
                 [clock.sample(t) for t in times[13:29]] +
                 [clock.sample(t) for t in times[29:]])
        self.assertEqual(full, split)

    def test_independent_drift_is_exact(self):
        slow = ClockDomain(40_000_000, 64, drift_ppb=-1000)
        fast = ClockDomain(40_000_000, 64, drift_ppb=1000)
        self.assertEqual(slow.sample(1_000_000_000_000).raw_counter, 39_999_960)
        self.assertEqual(fast.sample(1_000_000_000_000).raw_counter, 40_000_040)

    def test_phase_and_initial_counter_are_distinct(self):
        clock = ClockDomain(250_000_000_000, 8, phase_ps=1, initial_counter=255)
        self.assertEqual(clock.sample(0).raw_counter, 255)
        self.assertEqual(clock.sample(2).raw_counter, 255)
        self.assertEqual(clock.sample(3).raw_counter, 0)
        self.assertEqual(clock.time_of_elapsed_tick(1), 3)

    def test_width_limits_and_invalid_parameters(self):
        for width in (0, -1, 65, True, 2.5):
            with self.subTest(width=width), self.assertRaises(ValueError):
                ClockDomain(40_000_000, width)
        for width in (1, 64):
            self.assertEqual(ClockDomain(40_000_000, width).sample(0).raw_counter, 0)
        with self.assertRaises(ValueError):
            ClockDomain(40_000_000, 8, initial_counter=256)
        with self.assertRaises(ValueError):
            ClockDomain(40_000_000, 8, drift_ppb=-1_000_000_000)
        with self.assertRaises(ValueError):
            ClockDomain(40_000_000, 8, resets=(CounterReset(5), CounterReset(5)))


class RunTests(unittest.TestCase):
    def test_empty_physics_still_has_all_periodic_boundaries(self):
        cfg = config()
        run = simulate(cfg)
        for source, records in run.observations.items():
            self.assertEqual(sum(r["kind"] == "periodic_trigger" for r in records), 3)
            self.assertFalse(any(r["kind"] == "physics_trigger" for r in records))
        times = [r["truth_time_ps"] for r in run.truth
                 if r["source_id"] == "trigger-board" and r["kind"] == "periodic_trigger"]
        self.assertEqual(times, [0, 1_000_000_000, 2_000_000_000])

    def test_periodic_does_not_reset_timestamp(self):
        cfg = config()
        cfg["sensors"][0]["initial_counter"] = 13
        records = simulate(cfg).observations["layer0"]
        pulses = [r for r in records if r["kind"] == "periodic_trigger"]
        self.assertEqual([r["clock_counter"] for r in pulses], [13, 40013, 80013])
        self.assertEqual([r["local_trigger_count"] for r in pulses], [1, 2, 3])

    def test_missed_periodic_shifts_local_count_without_oracle(self):
        cfg = config()
        cfg["sensors"][0]["missed_periodic_ids"] = [1]
        run = simulate(cfg)
        pulses = [r for r in run.observations["layer0"] if r["kind"] == "periodic_trigger"]
        self.assertEqual([r["local_trigger_count"] for r in pulses], [1, 2])
        self.assertEqual([r["clock_counter"] for r in pulses], [0, 80000])
        allowed = {"schema", "source_id", "sequence", "kind", "clock_counter",
                   "local_trigger_count", "local_sync_count"}
        for record in run.observations["layer0"]:
            self.assertLessEqual(set(record), allowed)
        omitted = [r for r in run.truth if r.get("received") is False]
        self.assertEqual(len(omitted), 1)
        self.assertEqual(omitted[0]["board_periodic_id"], 1)
        self.assertIsNone(omitted[0]["observation_sequence"])

    def test_timestamp_reset_does_not_reset_other_counters_or_add_marker(self):
        cfg = config()
        cfg["sensors"][0]["counter_resets"] = [{"time_ps": 1_000_000_000, "value": 7}]
        run = simulate(cfg)
        records = run.observations["layer0"]
        pulses = [r for r in records if r["kind"] == "periodic_trigger"]
        self.assertEqual([r["clock_counter"] for r in pulses], [0, 7, 40007])
        self.assertEqual([r["local_trigger_count"] for r in pulses], [1, 2, 3])
        sync = [r for r in records if r["kind"] == "sync_boundary"]
        self.assertEqual([r["local_sync_count"] for r in sync], list(range(81)))
        self.assertFalse(any(r["kind"] == "counter_reset" for r in records))
        self.assertTrue(any(r["kind"] == "counter_reset" for r in run.truth))
        self.assertEqual([r["sequence"] for r in records], list(range(len(records))))

    def test_boundary_ties_put_periodic_before_physics(self):
        cfg = config()
        cfg["physics_triggers"] = [{"time_ps": 1_000_000_000, "pattern": 3},
                                   {"time_ps": 0, "pattern": 5}]
        run = simulate(cfg)
        records = run.observations["trigger-board"]
        self.assertEqual([r["kind"] for r in records],
                         ["periodic_trigger", "physics_trigger", "periodic_trigger",
                          "physics_trigger", "periodic_trigger"])
        self.assertEqual([r["pattern"] for r in records if "pattern" in r], [5, 3])
        self.assertEqual(run.observations, simulate(copy.deepcopy(cfg)).observations)

    def test_board_counter_reset_does_not_move_periodic_schedule(self):
        cfg = config()
        cfg["board"]["counter_resets"] = [{"time_ps": 900_000_000, "value": 5}]
        run = simulate(cfg)
        pulses = [r for r in run.truth if r["source_id"] == "trigger-board"
                  and r["kind"] == "periodic_trigger"]
        self.assertEqual([r["truth_time_ps"] for r in pulses], [0, 1_000_000_000, 2_000_000_000])
        self.assertEqual([r["clock_counter"] for r in pulses], [0, 10005, 110005])

    def test_sync_phase_has_no_fake_startup_sync(self):
        cfg = config()
        cfg["sensors"][0]["sync_phase_ticks"] = 200
        run = simulate(cfg)
        edges = [r for r in run.truth if r["source_id"] == "layer0"
                 and r["kind"] == "sync_boundary"]
        self.assertEqual(edges[0]["truth_time_ps"], 5_000_000)
        self.assertFalse(any(r["truth_time_ps"] == 0 for r in edges))
        initial = run.manifest["truth_only_initial_windows"]["layer0"]
        self.assertEqual(initial, {"true_window_index": -1,
                                  "start_time_ps": -20_000_000,
                                  "end_time_ps": 5_000_000,
                                  "partial_at_start": True})
        self.assertTrue(any(r["kind"] == "initial_window_state" for r in run.truth))
        self.assertFalse(any(r["kind"] == "initial_window_state"
                             for r in run.observations["layer0"]))

    def test_whole_clock_ticks_in_phase_are_preserved_for_sync(self):
        cfg = config()
        cfg["sensors"][0]["phase_ps"] = 5_000_000
        run = simulate(cfg)
        edges = [r for r in run.truth if r["source_id"] == "layer0"
                 and r["kind"] == "sync_boundary"]
        self.assertEqual(edges[0]["truth_time_ps"], 20_000_000)
        self.assertEqual(edges[0]["true_window_index"], 1)
        self.assertEqual(run.manifest["truth_only_initial_windows"]["layer0"]["start_time_ps"],
                         -5_000_000)
        clock = ClockDomain.from_config(cfg["sensors"][0])
        self.assertEqual(clock.time_of_oscillator_tick(0), -5_000_000)
        self.assertEqual(clock.time_of_oscillator_tick(1000), 20_000_000)

    def test_all_counter_kinds_wrap_independently(self):
        cfg = config()
        cfg["frame_count"] = 4
        cfg["board"].update(nominal_hz=1_000_000_000_000, width_bits=2,
                            period_ticks=4, periodic_counter_bits=2,
                            physics_counter_bits=2)
        cfg["sensors"][0].update(nominal_hz=1_000_000_000_000, width_bits=3,
                                sync_period_ticks=3, window_counter_bits=2,
                                trigger_counter_bits=1)
        cfg["physics_triggers"] = [{"time_ps": t, "pattern": 3}
                                   for t in (1, 2, 3, 5, 6)]
        run = simulate(cfg)
        board = run.observations["trigger-board"]
        periodic = [r for r in board if r["kind"] == "periodic_trigger"]
        self.assertEqual([r["periodic_id"] for r in periodic], [0, 1, 2, 3, 0])
        self.assertEqual([r["clock_counter"] for r in periodic], [0, 0, 0, 0, 0])
        physics = [r for r in board if r["kind"] == "physics_trigger"]
        self.assertEqual([r["physics_count"] for r in physics], [1, 2, 3, 0, 1])
        sensor = run.observations["layer0"]
        received = [r for r in sensor if r["kind"] == "periodic_trigger"]
        self.assertEqual([r["local_trigger_count"] for r in received], [1, 0, 1, 0, 1])
        self.assertEqual([r["clock_counter"] for r in received], [0, 4, 0, 4, 0])
        sync = [r for r in sensor if r["kind"] == "sync_boundary"]
        self.assertEqual([r["local_sync_count"] for r in sync], [0, 1, 2, 3, 0, 1])
        self.assertEqual([r["sequence"] for r in sensor], list(range(len(sensor))))

    def test_negative_internal_window_index_is_only_truth(self):
        cfg = config()
        cfg["sensors"][0].update(phase_ps=-30_000_000, window_counter_bits=2)
        run = simulate(cfg)
        edge = next(r for r in run.truth if r["source_id"] == "layer0"
                    and r["kind"] == "sync_boundary")
        observed = next(r for r in run.observations["layer0"]
                        if r["kind"] == "sync_boundary")
        self.assertEqual(edge["true_window_index"], -1)
        self.assertEqual(edge["truth_time_ps"], 5_000_000)
        self.assertEqual(observed["local_sync_count"], 3)
        self.assertNotIn("true_window_index", observed)

    def test_explicit_counter_widths_schema_and_sync_phase_are_checked(self):
        for owner, field in (("board", "periodic_counter_bits"),
                             ("board", "physics_counter_bits"),
                             ("sensor", "window_counter_bits"),
                             ("sensor", "trigger_counter_bits")):
            for value in (0, 65, True, 1.5):
                cfg = config()
                target = cfg["board"] if owner == "board" else cfg["sensors"][0]
                target[field] = value
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    simulate(cfg)
            cfg = config()
            target = cfg["board"] if owner == "board" else cfg["sensors"][0]
            del target[field]
            with self.subTest(missing=field), self.assertRaises(KeyError):
                simulate(cfg)
        for phase in (-1, 1000, 1.5, True):
            cfg = config()
            cfg["sensors"][0]["sync_phase_ticks"] = phase
            with self.subTest(phase=phase), self.assertRaises(ValueError):
                simulate(cfg)
        cfg = config()
        cfg["schema"] = "different-schema"
        with self.assertRaises(ValueError):
            simulate(cfg)

    def test_config_and_end_boundary_validation(self):
        cfg = config()
        cfg["physics_triggers"] = [{"time_ps": 2_000_000_000, "pattern": 3}]
        with self.assertRaises(ValueError):
            simulate(cfg)
        cfg = config()
        cfg["sensors"][0]["source_id"] = "../escape"
        with self.assertRaises(ValueError):
            simulate(cfg)
        cfg = config()
        cfg["assumed_configuration"] = False
        with self.assertRaises(ValueError):
            simulate(cfg)
        cfg = config()
        cfg["profile"] = "hardware-compatible"
        with self.assertRaises(ValueError):
            simulate(cfg)

    def test_writing_separates_observations_and_truth_and_refuses_reuse(self):
        run = simulate(config())
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "run"
            write_run(run, output)
            self.assertTrue((output / "truth.jsonl").is_file())
            self.assertTrue((output / "observed" / "layer0.jsonl").is_file())
            manifest = json.loads((output / "manifest.json").read_text())
            self.assertFalse(manifest["hardware_compatibility_verified"])
            self.assertIn("not MXCR", manifest["scope"])
            with self.assertRaises(FileExistsError):
                write_run(run, output)

    def test_manifest_configuration_is_a_reproducible_snapshot(self):
        cfg = config()
        expected = copy.deepcopy(cfg)
        run = simulate(cfg)
        cfg["frame_count"] = 99
        cfg["sensors"][0]["phase_ps"] = 12345
        cfg["physics_triggers"].append({"time_ps": 1, "pattern": 3})
        self.assertEqual(run.manifest["truth_only_configuration"], expected)


if __name__ == "__main__":
    unittest.main()

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from validation.run93_set_timing import summarize


class SetTimingTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.run = Path(temp.name)/"run-93-test"
        (self.run/"builder").mkdir(parents=True)
        (self.run/"mille").mkdir()
        self.write("manifest.json", dict(run_id=self.run.name, config=dict(
            run_number=93, alignment=dict(accepted_tracks_per_batch=2))))
        self.write("builder/summary.json", dict(frames=6, integration_window_ps=50_000_000))
        self.records = [dict(run_id=self.run.name, run_number=93, timeframe_id=i, offset=offset)
                        for i, offset in enumerate([0, 12, 24, 51, 63, 75])]
        self.acquisition()

    def write(self, name, doc):
        (self.run/name).write_text(json.dumps(doc))

    def acquisition(self):
        (self.run/"builder/acquisition.jsonl").write_text(
            "".join(json.dumps(row)+"\n" for row in self.records))

    def verify(self, full, partial, selected=None):
        self.write("verification.json", dict(passed=True, run_id=self.run.name, timeframes=6,
                   complete_batches=full, partial_tracks=partial, selected=2*full+partial if selected is None else selected))

    def batch(self, version, index, tfs, size=2, **extra):
        complete = len(tfs) == size
        filename = f"mille/v{version}-batch-{index}." + ("complete" if complete else "incomplete") + ".json"
        events = [dict(version=version, tf_id=tf, input_sequence=tf+100, run_number=93,
                       committed_unix_ns=(tf+1)*10**12) for tf in tfs]
        self.write(filename, dict(run_id=self.run.name, run_number=93, version=version,
                   batch_sequence=index, batch_size=size, accepted_tracks=len(tfs),
                   pede_eligible=complete, events=events, **extra))

    def test_acquisition_boundaries_and_rollover(self):
        self.verify(3, 1)
        self.batch(0, 0, [1, 0])
        self.batch(0, 1, [3, 2])
        self.batch(0, 2, [3])
        self.batch(1, 0, [4, 5])
        result = summarize(self.run)
        a, b, tail, fresh = result["sets"]
        self.assertNotIn("max_set_seconds", result)
        self.assertNotIn("close_reason", a)
        self.assertEqual((a["first_sequence"], a["last_sequence"]), (100, 101))
        self.assertEqual(result["complete_span_s"], dict(min=.0006, max=.00135))
        self.assertEqual(result["adjacent_complete_span_s"], dict(min=.00255, max=.00255))
        self.assertEqual(b["previous"], dict(gap_s=.0006, shared_tfs=0,
                         combined_span_s=.00255, ordered_disjoint=True))
        self.assertFalse(tail["complete"])
        self.assertEqual(tail["span_s"], 0.)
        self.assertEqual(tail["previous"]["shared_tfs"], 1)
        self.assertFalse(tail["previous"]["ordered_disjoint"])
        self.assertIsNone(fresh["previous"])
        json.dumps(result, allow_nan=False)

    def test_optional_timing_diagnostics(self):
        self.write("manifest.json", dict(run_id=self.run.name, config=dict(
            run_number=93, alignment=dict(accepted_tracks_per_batch=2, max_set_seconds=.001))))
        self.verify(2, 1, selected=4)
        limits = dict(track_limit=2, max_set_windows=20)
        self.batch(0, 0, [0], size=1, first_window=0, last_window=0, close_reason="time", **limits)
        self.batch(0, 1, [2, 2], first_window=24, last_window=24, close_reason="count", **limits)
        tail = dict(limits, first_window=51, last_window=51, close_reason="end")
        self.batch(0, 2, [3], **tail)
        report = summarize(self.run)
        self.assertEqual(report["max_set_seconds"], .001)
        self.assertEqual([s["close_reason"] for s in report["sets"]], ["time", "count", "end"])
        for change in (dict(close_reason="time"), dict(last_window=52), dict(max_set_windows=19)):
            self.batch(0, 2, [3], **dict(tail, **change))
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "Inconsistent timing"):
                summarize(self.run)

    def test_variable_size_and_ineligible_intervals(self):
        self.verify(3, 1, selected=5)
        self.batch(0, 0, [0], size=1)
        self.batch(0, 1, [1, 2])
        self.batch(0, 2, [3])
        self.batch(0, 3, [5], size=1)
        result = summarize(self.run)
        self.assertEqual([s["complete"] for s in result["sets"]], [True, True, False, True])
        self.assertEqual([s["batch_size"] for s in result["sets"]], [1, 2, 2, 1])
        self.assertEqual(result["track_limit"], 2)
        self.assertEqual(result["adjacent_complete_span_s"], dict(min=.0012, max=.0012))

    def test_oversized_set(self):
        self.verify(1, 0, selected=3)
        self.batch(0, 0, [0, 1, 2], size=3)
        with self.assertRaisesRegex(ValueError, "Inconsistent"):
            summarize(self.run)

    def test_interleaved_worker_completions(self):
        self.verify(2, 0)
        self.batch(0, 0, [0, 3])
        self.batch(0, 1, [1, 2])
        prev = summarize(self.run)["sets"][1]["previous"]
        self.assertEqual(prev["gap_s"], -.00195)
        self.assertEqual(prev["shared_tfs"], 0)
        self.assertFalse(prev["ordered_disjoint"])

    def test_no_selected_tracks(self):
        self.verify(0, 0)
        report = summarize(self.run)
        self.assertEqual(report["sets"], [])
        self.assertIsNone(report["complete_span_s"])
        self.assertIsNone(report["adjacent_complete_span_s"])

    def test_corrupt_acquisition_is_not_replaced_by_processing_time(self):
        self.verify(1, 0)
        self.batch(0, 0, [0, 1])
        for change in [dict(run_id="other"), dict(offset=True), dict(timeframe_id=1),
                       dict(offset=25), dict(offset=-1)]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                original = self.records[0]
                self.records[0] = dict(original, **change)
                self.acquisition()
                self.records[0] = original
                summarize(self.run)
        self.records.pop()
        self.acquisition()
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            summarize(self.run)

    def test_missing_and_mismatched_receipts(self):
        self.verify(1, 0)
        with self.assertRaisesRegex(ValueError, "Missing"):
            summarize(self.run)
        self.batch(0, 0, [1, 9])
        with self.assertRaisesRegex(ValueError, "Unmatched"):
            summarize(self.run)
        self.batch(0, 0, [1, 2])
        self.batch(0, 2, [4, 5])
        with self.assertRaisesRegex(ValueError, "sequence"):
            summarize(self.run)

"""Differential checks against the finite-session builder."""
import unittest

from mosaixReplayer.online_tf import OnlineTFBuilder
from mosaixReplayer.opaque_replay import SOURCES
from mosaixReplayer.temp_tf import BOARD, build_temp_tf
from validation.benchmark_tf_builder import acquisition, marker_rows


class IncrementalTFTest(unittest.TestCase):
    def builder(self, count, **kwargs):
        builder = OnlineTFBuilder(acquisition(count), timeout_ms=10, **kwargs)
        self.addCleanup(builder.close)
        return builder

    def test_prefixes_with_wrap_drift_loss_and_crossing_windows(self):
        builder = self.builder(20)
        rows = []
        for i in range(21):
            for row in marker_rows(i):
                kind, source = row["kind"], row["source_id"]
                if (source == "layer2" and i == 7 and kind == "periodic_trigger" or
                        source == "layer4" and i == 9 and kind == "sync_boundary"):
                    continue
                if source == "layer1":
                    row["clock_counter"] += i if kind == "periodic_trigger" else 123
                row["clock_counter"] = (row["clock_counter"] - 50000) % 2**32
                rows.append(row)
                builder.observation(row, i * 20)
            if i < 2:
                continue
            for source in SOURCES:
                builder.watermark(source, i-2)
            frame, = builder.ready(i * 20)
            frame.pop("publication")
            expected = build_temp_tf(rows, acquisition(20))["frames"][i-2]
            self.assertEqual(frame, expected)
        self.assertEqual(len(builder.boundaries), 2)

    def test_old_window_hit_is_audited_once_after_many_publications(self):
        events = []
        builder = self.builder(500, on_audit=events.append)
        for i in range(501):
            for row in marker_rows(i):
                builder.observation(row, i)
            if i:
                for source in SOURCES:
                    builder.watermark(source, i-1)
                frame, = builder.ready(i)
                self.assertEqual(frame["index"], i-1)
                self.assertEqual(len(builder.boundaries), 1)
        hit = list(marker_rows(0))[2]
        hit.update(sequence=1002, kind="pixel_data", clock_counter=40000,
                   local_trigger_count=2, tile=1, pixel_x=2, pixel_z=3, signal=4)
        builder.observation(hit, 501)
        self.assertEqual(builder.ready(600), [])
        self.assertEqual(builder.finish(), [])
        self.assertEqual([e for e in events if e["kind"] == "late_hit"],
                         [dict(kind="late_hit", source="layer0", observation=hit, frame=0)])
        with self.assertRaisesRegex(ValueError, "Non-increasing"):
            builder.observation(hit, 502)

    def test_board_arrives_last_and_timeout_keeps_missing_layer(self):
        builder = self.builder(8)
        rows = [r for i in range(9) for r in marker_rows(i) if r["source_id"] != "layer3"]
        rows.sort(key=lambda row: row["source_id"] == BOARD)
        for row in rows:
            builder.observation(row, 0)
        for source in SOURCES:
            if source != "layer3":
                builder.watermark(source, 7)
        self.assertFalse(builder.ready(9))
        frames = builder.ready(10)
        self.assertEqual(len(frames), 8)
        expected = build_temp_tf(rows, acquisition(8))
        for frame, reference in zip(frames, expected["frames"]):
            self.assertEqual(frame.pop("publication"), dict(reason="timeout",
                             missing_watermarks=["layer3"], unresolved_layers=["layer3"]))
            self.assertEqual(frame, reference)
        with self.assertRaises(ValueError):
            builder.watermark(BOARD, 6)
        with self.assertRaises(ValueError):
            builder.watermark(BOARD, 8)

    def test_parent_ignores_legacy_physics_clock_and_payload(self):
        builder = self.builder(2, include_physics=False)
        for row in marker_rows(0):
            builder.observation(row, 0)
        trigger = next(marker_rows(0))
        trigger.pop("periodic_id")
        trigger.update(kind="physics_trigger", clock_counter=2**32 - 1, sequence=1,
                       physics_count=1, pattern=42)
        builder.observation(trigger, 0)
        for row in marker_rows(1):
            if row["source_id"] == BOARD:
                row["sequence"] = 2
            builder.observation(row, 1)
        for source in SOURCES:
            builder.watermark(source, 0)
        frame, = builder.ready(1)
        self.assertEqual(frame["board_end_tick"], 100000)
        self.assertEqual(frame["occupancy"], "empty")
        self.assertEqual(frame["board"]["physics_triggers"], [])
        self.assertEqual(frame["completeness"], "complete")

    def test_delayed_and_unmatched_hits_and_board_physics(self):
        builder = self.builder(4)
        rows = []
        for i in range(5):
            for row in marker_rows(i):
                if row["source_id"] == BOARD:
                    row["sequence"] *= 2
                    rows.append(row)
                    if i < 4:
                        rows.append(dict(schema=row["schema"], source_id=BOARD, sequence=2*i+1,
                                         clock_counter=(i+1)*100000, kind="physics_trigger",
                                         physics_count=i, pattern=3))
                else:
                    rows.append(row)
        for seq, count in enumerate((0, 3, 21), 10):
            hit = list(marker_rows(0))[2]
            hit.update(sequence=seq, kind="pixel_data", clock_counter=(count+1)*40000,
                       local_sync_count=count, local_trigger_count=2, tile=1, pixel_x=2, pixel_z=3, signal=4)
            rows.append(hit)
        for row in rows:
            builder.observation(row, 0)
        for source in SOURCES:
            builder.watermark(source, 3)
        expected = build_temp_tf(rows, acquisition(4))
        frames = builder.ready(1)
        for frame in frames:
            self.assertEqual(frame.pop("publication")["reason"], "watermark")
        self.assertEqual(frames, expected["frames"])
        audit = builder.finish()
        self.assertEqual(audit, [dict(kind="unassigned", source=source, observation=entry)
                                 for source, entries in expected["unassigned"].items() for entry in entries])

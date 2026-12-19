import unittest

from calibration.mosaix_tf_audit import Audit


class TimeframeAuditTests(unittest.TestCase):
    stream = 2**64 - 1

    def audit(self, count=2):
        obj = Audit(dict(stream_id=self.stream, eos_sequence=count, data_messages_emitted=count), 42)
        self.addCleanup(obj.close)
        return obj

    def journal(self):
        return [f"{stage} {self.stream} {i} {i}" for stage in ("queued", "accepted", "ack", "emitted", "finished")
                for i in ((1, 0) if stage == "finished" else (0, 1))]

    def prepared(self, rows=None, children=0):
        obj = self.audit()
        obj.transport(self.journal() if rows is None else rows)
        for seq in (0, 1):
            obj.parent("unfolded", seq, seq, children if seq else 0)
            obj.parent("monitored", seq, seq)
        return obj

    def test_no_tf(self):
        self.assertEqual(self.audit(0).finish()["completed"], 0)

    def test_empty_and_reordered(self):
        result = self.prepared().finish()
        self.assertEqual(result["finish_order_inversions"], 1)
        self.assertEqual(result["zero_child_tfs"], 2)

    def test_repeated_reply_not_second_delivery(self):
        result = self.prepared(self.journal() + [f"reack {self.stream} 1 1"]).finish()
        self.assertEqual(result["repeated_acks"], 1)
        self.assertEqual(result["ack"], 2)
        self.assertFalse(result["sender_ack_verified"])

    def test_ack_before_admission(self):
        rows = self.journal()
        rows.insert(0, rows.pop(4))
        with self.assertRaisesRegex(ValueError, "premature"):
            self.prepared(rows).finish()

    def test_lost_and_duplicate_equal_totals(self):
        for offset in range(0, 10, 2):
            rows = self.journal()
            rows[offset] = rows[offset + 1]
            with self.subTest(stage=rows[offset]), self.assertRaisesRegex(ValueError, "duplicate.*missing"):
                self.prepared(rows).finish()

    def test_missing_entire_tf(self):
        rows = [r for r in self.journal() if r.endswith("0 0")]
        obj = self.audit()
        obj.transport(rows)
        obj.parent("unfolded", 0, 0, 0)
        obj.parent("monitored", 0, 0)
        with self.assertRaisesRegex(ValueError, "missing TF"):
            obj.finish()

    def test_invalid_identity_or_failure(self):
        for row in ("ack 33 0 0", f"queued {self.stream} 0 1", f"queued {self.stream} 2 2",
                    f"ack_failed {self.stream} 0 0"):
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.audit().transport([row])

    def test_multiple_children_zero_tracks(self):
        obj = self.prepared(children=2)
        for stage in obj.child_stages:
            for idx in (1, 0):
                obj.child(stage, 1, 1, idx, tracks=0, selected=0)
        self.assertEqual(obj.finish()["completed"], 2)

    def test_child_stage_substitution(self):
        for bad in Audit.child_stages:
            obj = self.prepared(children=2)
            for stage in obj.child_stages:
                for idx in (0, 1):
                    obj.child(stage, 1, 1, 0 if stage == bad else idx)
            with self.subTest(stage=bad), self.assertRaisesRegex(ValueError, "duplicate"):
                obj.finish()

    def test_parent_finish_alone_insufficient(self):
        with self.assertRaisesRegex(ValueError, "child coverage"):
            self.prepared(children=1).finish()

    def test_wrong_tracking_count_for_child(self):
        obj = self.prepared(children=2)
        for idx in (0, 1):
            obj.child("children", 1, 1, idx)
            obj.child("tracking", 1, 1, idx, tracks=idx, selected=0)
            obj.child("mille", 1, 1, idx, selected=0)
            obj.child("podio", 1, 1, idx, tracks=1-idx)
        with self.assertRaisesRegex(ValueError, "inconsistent podio"):
            obj.finish()

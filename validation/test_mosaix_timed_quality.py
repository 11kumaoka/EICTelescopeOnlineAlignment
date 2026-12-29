"""Acquisition-limited Mille sets share policy and never share validation data."""
import json
from pathlib import Path
import struct
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from calibration.alignment import measured_online as online
from calibration.alignment import measured_quality as quality
from calibration.alignment import versioned_pede as pede
from research_common import digest
from validation import test_measured_quality as fixtures
from validation import test_mosaix_measured_online as feedback


def timed(path, count, start=0, limit=20, windows=100):
    """Trim the on-disk fixture to N records and seal with its actual size."""
    row = online.read(path)
    binary = Path(row["mille"])
    content = binary.read_bytes()
    end = 0
    for _ in range(count):
        words, = struct.unpack_from("<i", content, end)
        assert words < 0  # double-precision Mille
        end += 4 + 12 * (-words // 2)
    binary.write_bytes(content[:end])
    row.update(accepted_tracks=count, batch_size=count, events=row["events"][:count],
               binary_sha256=digest(binary), track_limit=limit, max_set_windows=windows,
               first_window=start, last_window=start+count-1, close_reason="count" if count==limit else "time")
    path.write_text(json.dumps(row))
    return row


class TimedQualityTest(TestCase):
    def setUp(self):
        self.fixture = fixtures.MeasuredQualityTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def test_integral_windows_and_legacy_policy(self):
        self.assertEqual(online.set_windows(.00005), 1)
        self.assertEqual(online.set_windows(.00015), 3)
        self.assertEqual(online.set_windows(5), 100000)
        for bad in (0, -1, True, None, .000051, "2", float("nan"), float("inf")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                online.set_windows(bad)
        base = dict(accepted_tracks_per_batch=20)
        self.assertEqual(online.policy_document(base), online.policy_document())
        self.assertEqual(online.policy_document(dict(base, max_set_seconds=.005)),
                         dict(online.policy_document(), max_set_windows=100, track_limit=20))

    def test_unequal_sets_and_independent_time_ranges(self):
        a, fit, step = self.fixture.sample()
        timed(a, 20)
        fit["receipt_sha256"] = digest(a)
        b = self.fixture.batch(0, 1, step)
        holdout = timed(b, 17, 100)
        self.assertEqual(quality.assess(a, b, fit)["status"], "quality_approved")
        for change in (dict(first_window=19), dict(last_window=200), dict(close_reason="count"),
                       dict(track_limit=21), dict(max_set_windows=101), dict(first_window=False),
                       dict(batch_size=20), dict(close_reason="end")):
            b.write_text(json.dumps(dict(holdout, **change)))
            with self.subTest(change=change):
                self.assertEqual(quality.assess(a, b, fit)["status"], "rejected")
        b.write_text(json.dumps(holdout))
        timed(b, 14, 100)
        self.assertEqual(quality.assess(a, b, fit)["status"], "insufficient_statistics")
        post = self.fixture.batch(1, 0, {})
        timed(post, 16, 200)
        self.assertEqual(quality.assess(a, post, fit, post=True)["status"], "retained")

    def test_timed_worker_and_legacy_isolation(self):
        case = feedback.FeedbackTest()
        case.setUp()
        self.addCleanup(case.doCleanups)
        timed(case.a, 20)
        timed(case.b, 17, 100)
        for path in (case.a, case.b):
            job = case.worker.job(path)/"result.json"
            row = online.read(path)
            job.write_text(json.dumps(dict(online.read(job), receipt_sha256=digest(path),
                                           accepted_tracks=row["accepted_tracks"],
                                           binary_sha256=row["binary_sha256"])))
        with self.assertRaises(ValueError):
            case.worker.consume(case.a)
        config = dict(accepted_tracks_per_batch=20, max_set_seconds=.005)
        policy = case.run/"measured_policy.json"
        policy.write_text(json.dumps(online.policy_document(config)))
        case.sha = digest(policy)
        case.receiver(0)
        worker = online.Worker(case.run, dict(sha256={policy.name: case.sha}, config=dict(alignment=config)), None)
        with patch.object(online.subprocess, "run") as run:
            worker.fit_pending()
            self.assertEqual(run.call_args.args[0][-4:], ["--tracks", "20", "--max-set-windows", "100"])
        worker.consume(case.a)
        worker.consume(case.b)
        self.assertTrue((case.box/"parent-0.json").is_file())
        wrong = case.inputs.batch(0, 2, case.step)
        with self.assertRaises(ValueError):
            worker.consume(wrong)

    def test_pede_checks_the_sealed_count_and_policy(self):
        a, fit, step = self.fixture.sample()
        timed(a, 20, limit=100)
        job = self.fixture.root/"job"
        job.mkdir()
        args = SimpleNamespace(tracks=100, max_set_windows=100, build=self.fixture.root, timeout=5)

        def solve(*unused):
            (job/"millepede.log").write_text("No rank defect of the symmetric matrix")
            (job/"millepede.res").write_text("".join(
                f"{e['label']} {e['value']} 0 0 {e['error']}\n" for e in fit["estimates"]))
            return {e["label"]: e["value"] for e in fit["estimates"]}, ["0", "OK"], .1

        with patch.object(pede, "run_pede", side_effect=solve) as invoke:
            pede.fit_mosaix(args, a, job)
            result = online.read(job/"result.json")
            self.assertEqual(result["status"], "fitted", result)
            self.assertEqual(result["accepted_tracks"], 20)
            for limit, windows in ((20, None), (100, 200), (101, 100)):
                args.tracks, args.max_set_windows = limit, windows
                pede.fit_mosaix(args, a, job)
                self.assertEqual(online.read(job/"result.json")["status"], "failed")
                self.assertNotIn("failure_kind", online.read(job/"result.json"))
            self.assertEqual(invoke.call_count, 1)

    def test_tiny_rank_deficient_set_is_a_failed_fit(self):
        self.fixture.identity.update(mode="xyzrxyz", fixed_layers=[], target_layers=list(range(6)))
        path = self.fixture.batch(0, 0, {})
        timed(path, 1, limit=5)
        job = self.fixture.root/"job"
        job.mkdir()
        args = SimpleNamespace(tracks=5, max_set_windows=100, build=self.fixture.root, timeout=5)
        with patch.object(pede, "run_pede") as invoke:
            pede.fit_mosaix(args, path, job)
            invoke.assert_not_called()
        result = online.read(job/"result.json")
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["accepted_tracks"], 1)
        self.assertIn("rank", result["error"])
        self.assertEqual(result["failure_kind"], "rank_deficient")
        self.assertEqual(result["receipt_sha256"], digest(path))

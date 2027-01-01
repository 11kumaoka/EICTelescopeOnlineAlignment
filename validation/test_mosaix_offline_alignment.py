"""Offline studies must read the production journals without consuming them."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest import TestCase
from unittest.mock import patch

from calibration.alignment import set_runner
from research_common import REPO, digest, write_json
from studies.offline_alignment import timed_replay as timed
from validation import test_mosaix_set_runner as fixtures
from validation.test_mosaix_wire_segments import SegmentedWire


class OfflineStudyTests(TestCase):
    def setUp(self):
        f = self.fixture = fixtures.SetTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.run = f.source
        f.rows([1, 2, 1, 1, 1])
        write_json(self.run/'verification.json', dict(run_id=self.run.name, passed=True, selected=6))
        write_json(self.run/'termination.json', dict(run_id=self.run.name, exit_code=0))
        self.args = argparse.Namespace(run=self.run, output=f.output, tracks=2, set_index=0,
                                       iterations=3, pede_iterations=3, policy=None, nominal=None)

    def receiver(self, direct):
        manifest = self.run/'manifest.json'
        src = timed.read(manifest)
        src['config']['wire_segment_tfs'] = 2
        if direct:
            src['config']['input_mode'] = 'direct-mxtf'
            (self.run/'builder/acquisition.jsonl').unlink()
        manifest.write_text(json.dumps(src))
        folder = self.run/'received'
        folder.mkdir()
        legacy = self.run/'builder/wire.jsonl'
        with SegmentedWire(folder, 2) as writer:
            for line in legacy.read_text().splitlines(True)[:5]:
                writer.write(line)
        legacy.unlink()

    def test_legacy_and_new_receiver_choose_same_full_parent_interval(self):
        self.args.set_index = 1
        before = timed.select(self.args)[0]
        self.assertEqual((before['source_selected'], before['complete_sets']), (6, 2))
        self.assertEqual((before['interval']['first_tf'], before['interval']['last_tf']), (2, 3))
        self.receiver(False)
        after = timed.select(self.args)[0]
        self.assertEqual(before['interval'], after['interval'])
        self.assertAlmostEqual(after['tf_start_span_s'], 0.0006)
        self.args.set_index = 2
        with self.assertRaisesRegex(ValueError, 'unavailable'):
            timed.select(self.args)

    def test_new_capture_cli_direct_has_no_clock_and_never_releases(self):
        self.receiver(True)
        capture = self.run.parent.parent
        write_json(capture/'configured.json', dict(run_id=self.run.name))
        env = dict(os.environ, INPUT_DIR=str(capture), STUDY_PY=sys.executable)
        output = subprocess.check_output(
            ['bash', str(REPO/'studies/offline_alignment/offline.sh'), 'plan', '--tracks', '2'],
            cwd=capture, env=env)
        plan = json.loads(output)
        self.assertIsNone(plan['tf_start_span_s'])
        self.assertEqual(plan['interval']['selected'], 3)
        self.assertFalse((self.run/'received/wire/released.json').exists())
        self.assertFalse(self.args.output.exists())

    def test_changed_input_or_released_journal_is_rejected(self):
        self.receiver(True)
        mask = self.run/'pixel_mask.json'
        old = mask.read_bytes()
        mask.write_text('[1]')
        with self.assertRaisesRegex(ValueError, 'Changed source'):
            timed.select(self.args)
        mask.write_bytes(old)
        (self.run/'received/wire/000000000000.jsonl').unlink()
        with self.assertRaisesRegex(ValueError, 'debug'):
            timed.select(self.args)

    def test_isolated_trial_replays_one_interval_and_checks_published_files(self):
        self.receiver(True)
        before = {p: digest(p) for p in self.run.rglob('*') if p.is_file()}
        info, model = timed.select(self.args)

        def replay(*a, **kw):
            return dict(self.fixture.replay(*a, **kw), mean_chi2=8.)

        fit = self.fixture.fit()
        fit['metrics']['chi2_ndf'] = 2.
        with patch.object(set_runner.set_replay, 'replay', replay), \
                patch.object(set_runner.set_fit, 'fit_set', return_value=fit):
            timed.trial(self.args, info, model)
        self.assertEqual([r['wire'] for r in self.fixture.calls], [info['interval']['wire_sha256']] * 2)
        self.assertEqual((info['status'], info['evaluations']), ('STABLE', 1))
        self.assertEqual(timed.read(self.args.output/'timing.json'), info)
        self.assertEqual(before, {p: digest(p) for p in self.run.rglob('*') if p.is_file()})

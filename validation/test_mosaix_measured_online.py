"""Measured publication and rollback on native-format synthetic records, without Docker."""
from contextlib import closing
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from calibration import mosaix_run_control as rc
from calibration.alignment import measured_online as online
from calibration.alignment.mosaix import model, settings
from calibration.alignment.mosaix_approval import publish, read
from calibration.mosaix_tf_audit import Audit
from geometry.mosaix import encode
from research_common import digest
from validation import test_measured_quality as fixtures


class FeedbackTest(unittest.TestCase):
    def setUp(self):
        self.inputs = fixtures.MeasuredQualityTest()
        self.inputs.setUp()
        self.addCleanup(self.inputs.doCleanups)
        self.run = self.inputs.root/"test"
        self.box = self.run/"mailbox"
        self.box.mkdir(parents=True)
        self.inputs.root = self.run/"mille"
        self.inputs.root.mkdir()
        policy = self.run/"measured_policy.json"
        publish(policy, online.policy_document())
        self.sha = digest(policy)
        manifest = dict(sha256={policy.name: self.sha},
                        config=dict(alignment=dict(accepted_tracks_per_batch=20)))
        self.worker = online.Worker(self.run, manifest, None)
        self.inputs.identity.update(mode="xyzrxyz", fixed_layers=[], target_layers=list(range(6)))
        self.a, self.fit, self.step = self.inputs.sample(
            {800301: .02, 800202: .005, 800103: -.003, 800204: .0005, 800305: -.001, 800406: .002})
        self.b = self.inputs.batch(0, 1, self.step)
        mapping = model(self.inputs.identity)
        publish(self.inputs.root/"surfaces.json", [
            dict(layer=l, tile=t, volume=encode(l, t, 0, 0), surface=12*l+t,
                 labels={"global_"+axis.lower(): key for key, (layer, axis) in mapping.items() if layer == l})
            for l in range(6) for t in range(12)])
        self.receiver(0)
        job = self.worker.job(self.a)
        job.mkdir(parents=True)
        shutil.copyfile(read(self.a)["mille"], job/"mille.dat")
        res = job/"millepede.res"
        res.write_text("".join(f"{e['label']} {e['value']} 0 0 {e['error']}\n" for e in self.fit["estimates"]))
        (job/"millepede.end").write_text("0 OK\n")
        self.fit.update(res_sha256=digest(res), parameters={str(k): v for k, v in self.step.items()})
        publish(job/"result.json", self.fit)
        self.unused_fit(self.b)

    def unused_fit(self, path):
        job = self.worker.job(path)
        job.mkdir()
        publish(job/"result.json", dict(status="failed", receipt_sha256=digest(path),
                                         fit_id=read(path)["fit_id"]))

    def receiver(self, version, **changes):
        data = dict(run_id="test", run_number=93, version=version, snapshot_sha256="snapshot"+str(version),
                    identity=self.inputs.identity, quality_policy_sha256=self.sha, eos=False,
                    cumulative_mm={str(i): [0., 0., 0.] for i in range(6)})
        data.update(changes)
        publish(self.box/f"v{version}.json", data)
        publish(self.box/"active.json", data)

    def test_six_dof_publication_and_rollback(self):
        self.worker.consume(self.a)
        self.assertFalse((self.box/"parent-0.json").exists())
        self.worker.consume(self.b)
        approved = read(self.box/"parent-0.json")
        self.assertEqual(approved["schema"], "mosaix-measured-approval-v1")
        self.assertEqual(len(approved["corrections"]), 72)
        self.assertEqual(len(approved["estimates"]), 36)
        self.assertTrue(approved["holdout_validated"])
        self.receiver(1, parent_version=0, batch_sequence=0)
        post = self.inputs.batch(1, 0, {k: -v for k, v in self.step.items()})
        self.unused_fit(post)
        self.worker.consume(post)
        restore = read(self.box/"parent-1.json")
        self.assertEqual(restore["restore_version"], 0)
        self.assertEqual(restore["restore_snapshot_sha256"], "snapshot0")
        self.assertEqual(restore["post_sha256"], digest(self.box/"post-v1.json"))
        self.receiver(2, restore_version=0)
        self.worker.active()
        self.assertTrue(self.worker.halted)
        self.assertEqual(self.worker.summary()["rollbacks"], 1)

    def test_stop_blocks_publication(self):
        self.worker.consume(self.a)
        (self.run/"stop.json").touch()
        self.worker.consume(self.b)
        self.assertFalse((self.box/"parent-0.json").exists())

    def test_changed_policy_blocks_publication(self):
        self.worker.consume(self.a)
        (self.run/"measured_policy.json").write_text("{}")
        self.worker.consume(self.b)
        self.assertFalse((self.box/"parent-0.json").exists())

    def test_version_intervals(self):
        with closing(Audit(dict(accepted=100, stream_id=4), 93)) as audit:
            audit.set_versions([0, 21, 70])
            audit.check_version(1, 21)
            audit.check_version(0, 20)
            self.assertEqual(audit.parent_counts(), {"0": 21, "1": 49, "2": 30})
            with self.assertRaises(ValueError):
                audit.check_version(2, 69)
            with self.assertRaises(ValueError):
                audit.set_versions([0, 70, 70])


class ReplayTest(unittest.TestCase):
    def test_reversed_interval_coverage(self):
        from validation.replay_mosaix_run93 import check_intervals
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path/"subtf-windows.jsonl").write_text("".join(
                json.dumps(dict(timeframe_id=i, sync=dict(trigger_ids=[t,t+1])))+"\n"
                for i,t in enumerate((1,3))))
            log = path/"audit.jsonl"
            event = dict(kind="skipped_reversed_stf", trigger_ids=[2,3],
                         reversed_layers=[3], dropped_layers=list(range(6)))
            log.write_text(json.dumps(event))
            self.assertEqual(check_intervals(path, 3, 2, 1), [2])
            for change in (dict(dropped_layers=[3]), dict(trigger_ids=[3,4]),
                           dict(trigger_ids=[4,5]), dict(reversed_layers=[])):
                log.write_text(json.dumps(dict(event, **change)))
                with self.assertRaises(RuntimeError):
                    check_intervals(path, 3, 2, 1)


class ConfigureTest(unittest.TestCase):
    def test_online_opt_in_and_references(self):
        c = rc._read(rc.REPO/"calibration/config/mosaix_run_example.json")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            c["output_directory"] = str(root/"runs")
            for n, refs in enumerate(([], [0, 5], [1, 4])):
                c["run_number"] = 90+n
                a = c["alignment"]
                a.update(online=True, accepted_tracks_per_batch=50, mode="xyzrxyz",
                         fixed_layers=refs, min_layers=5, require_endpoints=n < 2)
                path = root/"config.json"
                path.write_text(json.dumps(c))
                saved = rc.configure(path)
                run = root/"runs"/saved["run_id"]
                rc._validate_frozen(run, saved)
                params = saved["manifest"]["parameters"]
                self.assertEqual(params["telescope_zmq_source:mosaix_measured"], 1)
                self.assertNotIn("telescope_zmq_source:mosaix_simulation", params)
                self.assertNotIn("telescope_zmq_source:alignment_volume", params)
                self.assertEqual(len(model(settings(run/"alignment.json"))), (6-len(refs))*6)
                (run/"measured_policy.json").write_text("{}")
                with self.assertRaises(ValueError):
                    rc._inspect(run)
            for bad in (dict(online=1), dict(fit_only=True), dict(mode="full"),
                        dict(fixed_layers=[3, 3]), dict(fixed_layers=[4])):
                with self.assertRaises(ValueError):
                    rc._validate(dict(c, alignment={**c["alignment"], **bad}))

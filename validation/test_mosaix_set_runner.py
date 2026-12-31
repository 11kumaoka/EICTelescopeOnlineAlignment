"""Controller tests use real journals and geometry, with deterministic ACTS and solver doubles."""
import errno
from contextlib import ExitStack
from io import StringIO
import json
from pathlib import Path
import shutil
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

from calibration.alignment import set_runner as runner
from calibration.alignment.set_intervals import extract, intervals, read, set_windows
from mosaixReplayer.acquisition_log import AcquisitionLog
from research_common import REPO, digest, write_json
from validation import run93_sets
from visualization.mosaix.set_monitor import set_monitor


def journal(path, rows):
    path.write_text("".join(json.dumps(r)+"\n" for r in rows))


class SetTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.source = self.base/"runs/run-93-a"
        self.output = self.base/"result"
        (self.source/"builder").mkdir(parents=True)
        (self.source/"mille").mkdir()
        self.geometry = REPO/run93_sets.NOMINAL
        shutil.copyfile(self.geometry, self.source/"geometry.json")
        write_json(self.source/"pixel_mask.json", [])
        write_json(self.source/"manifest.json", dict(config=dict(run_number=93),
                   run_id=self.source.name, sha256={p.name:digest(p) for p in self.source.glob("*.json")}))
        self.rows([1,1,1,1,1])
        self.calls = []

    def rows(self, counts, number=93):
        n = len(counts)
        journal(self.source/"parents.jsonl", [dict(run=number, inputSequence=i, tfID=i, children=int(c >= 0),
                hits=0, alignmentVersion=0) for i,c in reversed(list(enumerate(counts)))])
        journal(self.source/"mille/events.jsonl", [dict(run=number, run_id=self.source.name, tf=i,
                sequence=i, event=0, version=0, tracks=[{}]*c) for i,c in enumerate(counts) if c >= 0])
        journal(self.source/"builder/acquisition.jsonl", [dict(run_number=number, run_id=self.source.name,
                timeframe_id=i, offset=12*i, end_offset=12*(i+1)) for i in range(n)])
        journal(self.source/"builder/wire.jsonl", [dict(timeframe_id=i, hits=[]) for i in range(n+1)])
        (self.source/"boundary.json").write_text(json.dumps(dict(accepted=n,run_id=self.source.name)))

    def replay(self, directory, stream, geometry, mask, **kw):
        self.calls.append(dict(**kw, wire=digest(stream), geometry=geometry))
        (directory/"audit").write_text("temporary file")
        if kw.get("final"):
            (directory/"reconstructed.root").write_text("fixture "+kw["calibration_id"])
        stats = dict(tracks=24, events=26, resolved=25, chi2_ndf=1., residual_um=6.,
                     accepted_digest=digest(stream))
        if kw.get("final") and kw["status"] == "STABLE":
            hist = dict(count=25, sum=0., sum_squares=0., bins=[0]*201+[25]+[0]*200)
            stats["stable_residuals"] = dict(x=[hist]*6, y=[hist]*6)
        return stats

    @staticmethod
    def fit(status="stable", step=0.):
        return dict(tracks=24, stage=2, next_stage=2, status=status, reason=status, trials=[],
                    delta=[[0.,step,0.,0.,0.,0.]]+[[0.]*6 for _ in range(5)],
                    errors=[[None]*6 for _ in range(6)], metrics=dict(
                        damping=1., sigma_scale=1., geometry_converged=status in ("stable", "geometry_converged")))

    def test_whole_tf_and_optional_acquisition_limit(self):
        self.rows([-1,1,2,0,1,0])
        all_rows = list(intervals(self.source, 2))
        self.assertEqual([(r["first_tf"],r["last_tf"],r["selected"]) for r in all_rows],
                         [(0,2,3),(3,5,1)])
        timed = list(intervals(self.source, 100, .0012))
        self.assertEqual([(r["first_tf"],r["last_tf"],r["close_reason"]) for r in timed],
                         [(0,1,"time"),(2,3,"time"),(4,5,"time")])
        with patch.object(runner.set_replay,"replay",self.replay), \
             patch.object(runner.set_fit,"fit_set",return_value=self.fit()) as solve:
            result = runner.Coordinator(self.source,self.output,seconds=.0012,
                                        search_cut=15.).process()
        self.assertEqual(solve.call_count,3)
        self.assertEqual([r["status"] for r in result["sets"]],["STABLE"]*3)

    def test_acquisition_end_offsets_and_partial_final_frame(self):
        for mode in ("periodic", "hit"):
            folder = self.base/mode
            folder.mkdir()
            with ExitStack() as stack:
                clock = AcquisitionLog(stack, folder, 93, self.source.name)
                if mode == "periodic":
                    clock.append(dict(frame=dict(index=0, layers={
                        "a":dict(window_begin=109, window_end=122, first_trigger_window=100),
                        "b":dict(window_begin=210, window_end=221, first_trigger_window=200)})))
                else:
                    clock.append(dict(frame=dict(index=0, begin=-12, end=0,
                                                 coverage=[dict(begin=-12, end=-2), dict(begin=-12, end=-1)])))
            stamp = read(folder/"acquisition.jsonl")
            self.assertEqual((stamp["offset"], stamp["end_offset"]), (9,21) if mode == "periodic" else (0,11))

    def test_timed_set_closes_without_waiting_for_next_tf_and_count_wins(self):
        self.rows([1, 1])
        part, = intervals(self.source, 100, .0012)
        self.assertEqual(part["close_reason"], "time")
        self.assertEqual(next(intervals(self.source, 2, .0012))["close_reason"], "tracks")
        self.rows([1, 1, 0])
        self.assertEqual(next(intervals(self.source, 100, .0012)), part)
        self.rows([1, 1])
        path = self.source/"builder/acquisition.jsonl"
        clock = list(map(json.loads, path.read_text().splitlines()))
        clock[-1]["end_offset"] = 23
        journal(path, clock)
        self.assertEqual(next(intervals(self.source, 100, .0012))["close_reason"], "end")
        clock[-1]["end_offset"] = 11
        journal(path, clock)
        with self.assertRaisesRegex(ValueError, "acquisition end"):
            list(intervals(self.source, 100, .0012))

    def test_legacy_clock_uses_only_proven_final_width(self):
        self.rows([0,0])
        path = self.source/"builder/acquisition.jsonl"
        clock = list(map(json.loads, path.read_text().splitlines()))
        for item in clock:
            del item["end_offset"]
        journal(path, clock)
        self.assertEqual(next(intervals(self.source, 100, .0012))["close_reason"], "end")
        log = path.with_name("subtf-windows.jsonl")
        layer = dict(window_begin=10, window_end=22, n_window=12)
        entry = dict(clock[1], schema="mosaix-subtf-windows-v1", mode="periodic-trigger",
                     layers=[dict(layer, layer_id=i) for i in range(6)])
        journal(log, [{}, entry, {}])
        self.assertEqual(next(intervals(self.source, 100, .0012))["close_reason"], "time")
        entry["layers"][1].update(window_end=21, n_window=11)
        journal(log, [{}, entry, {}])
        self.assertEqual(next(intervals(self.source, 100, .0012))["close_reason"], "end")

    def test_bad_journals_and_changed_slice_stop(self):
        part = next(intervals(self.source,1))
        wire = self.source/"builder/wire.jsonl"
        wire.write_bytes(wire.read_bytes().replace(b'"hits"', b'"Hits"'))
        with self.assertRaisesRegex(ValueError,"changed"):
            extract(self.source,part,self.base/"copy")
        self.rows([1,0])
        path = self.source/"mille/events.jsonl"
        path.write_bytes(path.read_bytes()[:-1])
        with self.assertRaisesRegex(ValueError,"Truncated"):
            list(intervals(self.source,1))

    def test_other_run_reuses_acquisition_settings_and_window_clock(self):
        self.source = self.source.rename(self.source.with_name("run-124-a"))
        path = self.source/"manifest.json"
        manifest = read(path)
        placement = read(REPO/"geometry/mosaix/development.json")
        placement["layer_x_mm"] = [201., 240., 282., 310., 367., 411.]
        geometry = self.source/"geometry.json"
        geometry.write_text(json.dumps(placement))
        manifest["sha256"]["geometry.json"] = digest(geometry)
        manifest.update(run_id=self.source.name, config=dict(
            run_number=124, integration_window_ps=25_000_000,
            tracking=dict(chi2_cut_off=9., recovery="seeds"),
            unfolder=dict(max_residual=2., preferred_seed_residual_mm=.5),
            alignment=dict(accepted_tracks_per_batch=8, min_layers=6)))
        path.write_text(json.dumps(manifest))
        self.rows([1]*5, number=124)
        with patch.object(runner.set_replay, "replay", self.replay), \
             patch.object(runner.set_fit, "fit_set", return_value=self.fit()):
            result = runner.Coordinator(self.source, self.output, seconds=.0006, jobs=1).process()
        self.assertEqual(result["track_limit"], 8)
        self.assertEqual([(r["first_tf"], r["last_tf"]) for r in result["sets"]], [(0,1),(2,3),(4,4)])
        self.assertEqual(len(self.calls), 5)
        for call in self.calls:
            self.assertEqual(call["acquisition"], manifest["config"])
            self.assertEqual(runner.set_replay.layer_x_mm(call["geometry"]), placement["layer_x_mm"])
            self.assertEqual((call["run_number"], call["cut"], call["seed_mm"], call["preferred_mm"]),
                             (124, 9., 2., .5))
        override = runner.Coordinator(self.source, self.base/"other", tracks=4, seed_mm=3., search_cut=20.)
        self.assertEqual([override.settings[k] for k in ("tracks", "seed_mm", "search_cut")], [4, 3., 20.])
        self.assertEqual(set_windows(.0000015, 750000), 2)
        for seconds, width in ((.00005, 30000000), (1, 0), (1, 2**33), (0, 1), (float("nan"), 1)):
            with self.assertRaises(ValueError):
                set_windows(seconds, width)

    def test_subset_uses_only_readout_layers_without_renumbering(self):
        path = self.source/"manifest.json"
        manifest = read(path)
        active = [0, 1, 2, 4, 5]
        manifest['config'].update(active_layers=active, tracking=dict(layers=[0, 1, 4, 5]))
        manifest['expected_active_layer_mask'] = sum(1 << i for i in active)
        path.write_text(json.dumps(manifest))
        coordinator = runner.Coordinator(self.source, self.output)
        self.assertEqual(coordinator.acquisition, manifest['config'])
        self.assertEqual(coordinator.progress['layer_count'], 6)
        self.assertEqual(len(runner._positions(coordinator.start)), 6)
        manifest['config']['tracking'] = dict(layers=[0, 1, 3, 5])
        path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, 'tracking layers'):
            runner.Coordinator(self.source, self.base/'bad')
        manifest['config']['tracking'] = dict(layers=active)
        manifest['expected_active_layer_mask'] = 63
        path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, 'readout mask'):
            runner.Coordinator(self.source, self.base/'bad')
        self.assertFalse((self.base/'bad').exists())

    def test_final_cleanup_retries_only_transient_scratch_errors(self):
        remove = shutil.rmtree
        failures = [errno.ENOTEMPTY, errno.EBUSY]

        def transient(path):
            if path.name == "set-000000" and failures:
                raise OSError(failures.pop(), "stale mount entry")
            remove(path)

        with patch.object(runner.set_replay, "replay", self.replay), \
             patch.object(runner.set_fit, "fit_set", return_value=self.fit()), \
             patch.object(runner.shutil, "rmtree", side_effect=transient):
            coord = runner.Coordinator(self.source, self.output, tracks=1)
            result = coord.process(first_only=True)
        self.assertEqual(result["state"], "COMPLETED")
        self.assertFalse(failures or coord.scratch.exists())
        self.assertTrue((coord.root/"set-000000/reconstructed.root").is_file())
        for code, expected in ((errno.ENOTEMPTY, 5), (errno.EACCES, 1)):
            with patch.object(runner.shutil, "rmtree", side_effect=OSError(code, "persistent")) as delete, \
                 patch.object(runner.time, "sleep"), self.assertRaises(OSError):
                runner._remove_trial(coord.scratch/"does-not-exist")
            self.assertEqual(delete.call_count, expected)

    def test_busy_worker_directory_is_retried_after_all_sets_and_keeps_stable_geometry(self):
        remove = shutil.rmtree
        coord = runner.Coordinator(self.source, self.output, tracks=2, jobs=1)
        busy = coord.scratch/"set-000000"

        def stale(path):
            if path == busy:
                raise OSError(errno.ENOTEMPTY, "Directory not empty", str(path/"iteration-0"))
            remove(path)

        with patch.object(runner.set_replay, "replay", self.replay), \
             patch.object(runner.set_fit, "fit_set", return_value=self.fit()), \
             patch.object(runner.shutil, "rmtree", side_effect=stale), \
             patch.object(runner.time, "sleep"), patch("sys.stderr", new_callable=StringIO) as log:
            first, second, tail = coord.process()["sets"]
        self.assertIn("Directory not empty", log.getvalue())
        self.assertEqual(first["status"], "STABLE")
        self.assertEqual(second["initial_id"], first["calibration_id"])
        self.assertEqual(tail["status"], "INCOMPLETE")
        self.assertFalse((coord.root/"set-000000.log").exists())
        self.assertFalse(coord.scratch.exists())
        self.assertNotIn("cleanup_warning", coord.progress)
        self.assertEqual(run93_sets.verify(self.output, self.source)["stable"], 2)

    def test_persistent_busy_scratch_is_reported_without_invalidating_verified_output(self):
        coord = runner.Coordinator(self.source, self.output, tracks=1)
        stale = OSError(errno.EBUSY, "Busy mount", str(coord.scratch/"set-000000/iteration-0"))
        with patch.object(runner.set_replay, "replay", self.replay), \
             patch.object(runner.set_fit, "fit_set", return_value=self.fit()), \
             patch.object(runner.shutil, "rmtree", side_effect=stale), \
             patch.object(runner.time, "sleep"), patch("sys.stderr", new_callable=StringIO) as log:
            result = coord.process(first_only=True)
        self.assertEqual(result["state"], "COMPLETED")
        self.assertIn("Busy mount", read(coord.root/"progress.json")["cleanup_warning"])
        self.assertIn("Busy mount", log.getvalue())
        self.assertTrue(coord.scratch.exists())
        self.assertEqual(run93_sets.verify(self.output, self.source, first_only=True)["stable"], 1)

    def test_cleanup_does_not_hide_primary_error_or_ignore_permissions(self):
        denied = PermissionError(errno.EACCES, "Cannot clean up")
        for failure in (None, ValueError("Original fit error")):
            coord = runner.Coordinator(self.source, self.output/str(failure), tracks=1)
            with patch.object(runner.set_replay, "replay", self.replay), \
                 patch.object(runner.set_fit, "fit_set", side_effect=failure, return_value=self.fit()), \
                 patch.object(runner.shutil, "rmtree", side_effect=denied), \
                 self.assertRaisesRegex(type(failure or denied), "Original fit error" if failure else "Cannot clean up"):
                coord.process(first_only=True)
            result = read(coord.root/"progress.json")
            self.assertEqual(result["state"], "FAILED")
            self.assertEqual(result["sets"][0]["status"], "FAILED")
            self.assertEqual(result["reason"], str(failure or denied))
            self.assertFalse((coord.root/"set-000000").exists())

    def test_cleanup_stays_in_scratch_and_respects_debug(self):
        coord = runner.Coordinator(self.source, self.output)
        link = coord.scratch/"set-000000"
        link.symlink_to(self.source, target_is_directory=True)
        for path in (coord.root, self.source, link/"builder"):
            with self.assertRaisesRegex(ValueError, "Refusing cleanup"):
                coord._cleanup(path)
        self.assertTrue((self.source/"builder/wire.jsonl").exists())
        debug = runner.Coordinator(self.source, self.output/"other", debug=True, tracks=1)
        with patch.object(runner.set_replay, "replay", self.replay), \
             patch.object(runner.set_fit, "fit_set", return_value=self.fit()):
            debug.process(first_only=True)
        self.assertTrue((debug.scratch/"set-000000/iteration-0/audit").is_file())

    def test_same_interval_replayed_stable_inheritance_and_cleanup(self):
        with patch.object(runner.set_replay,"replay",self.replay), \
             patch.object(runner.set_fit,"fit_set",side_effect=[
                 self.fit("update",.05),self.fit(),self.fit()]):
            coord = runner.Coordinator(self.source,self.output,tracks=2,search_cut=150.,jobs=1)
            result = coord.process()
        first, second, tail = result["sets"]
        self.assertEqual(first["status"],"STABLE")
        self.assertEqual(len({c["wire"] for c in self.calls[:3]}),1)
        self.assertEqual({(c["cut"], c["preferred_mm"], c["seed_mm"]) for c in self.calls},
                         {(150., 3., 5.)})
        self.assertNotEqual(self.calls[0]["geometry"],self.calls[1]["geometry"])
        self.assertEqual(self.calls[1]["geometry"],self.calls[2]["geometry"])
        self.assertEqual(second["initial_id"],first["calibration_id"])
        self.assertEqual(tail["initial_id"],second["calibration_id"])
        self.assertEqual(tail["status"],"INCOMPLETE")
        self.assertFalse(coord.scratch.exists())
        self.assertFalse(list(self.output.rglob("wire.jsonl")))
        self.assertTrue((self.source/"builder/wire.jsonl").exists())
        self.assertEqual(len(list(self.output.rglob("*.root"))),3)
        self.assertEqual(run93_sets.verify(self.output,self.source)["stable"],2)
        self.assertTrue(set_monitor([self.output])["enabled"])
        with self.assertRaises(FileExistsError):
            runner.Coordinator(self.source,self.output)
        (coord.root/"set-000000/reconstructed.root").write_text("changed")
        with self.assertRaisesRegex(ValueError,"Inconsistent"):
            run93_sets.verify(self.output,self.source)

    def test_only_verified_stable_rows_publish_residuals_and_seed_following_sets(self):
        with patch.object(runner.set_replay, "replay", self.replay), patch.object(
                runner.set_fit, "fit_set", side_effect=[
                    self.fit("update", .01), self.fit("geometry_converged"), self.fit()]):
            coord = runner.Coordinator(self.source, self.output, tracks=2, jobs=1)
            held, stable, tail = coord.process()["sets"]
        self.assertEqual(held["status"], "GEOMETRY_CONVERGED")
        self.assertEqual(stable["initial_id"], held["initial_id"])
        self.assertEqual(tail["initial_id"], stable["calibration_id"])
        self.assertNotIn("stable_residuals", held)
        self.assertNotIn("stable_residuals", tail)
        self.assertTrue(all("stable_residuals" not in step for step in stable["history"]))
        self.assertEqual(stable["stable_residuals"]["x"][0]["count"], 25)
        self.assertEqual(run93_sets.verify(self.output, self.source)["stable"], 1)
        self.assertTrue(coord.progress["chi2_diagnostic_only"])

    def test_bad_histogram_cannot_be_published(self):
        def corrupt(*args, **kw):
            stats = self.replay(*args, **kw)
            if kw.get("final"):
                stats["stable_residuals"]["x"][0]["count"] += 1
            return stats
        with patch.object(runner.set_replay, "replay", corrupt), patch.object(
                runner.set_fit, "fit_set", return_value=self.fit()):
            coord = runner.Coordinator(self.source, self.output, tracks=1)
            with self.assertRaisesRegex(ValueError, "final residual"):
                coord.process(first_only=True)
        self.assertEqual(coord.latest[0], -1)
        self.assertNotIn("stable_residuals", coord.progress["sets"][0])

    def test_incomplete_final_counts_and_root_metadata_must_agree(self):
        with patch.object(runner.set_replay, "replay", self.replay):
            coord = runner.Coordinator(self.source, self.output, tracks=100)
            tail, = coord.process()["sets"]
        self.assertEqual((tail["status"], tail["selected"], tail["tracks"]), ("INCOMPLETE", 5, 24))
        path = coord.root/"set-000000/calibration.json"
        data = read(path)
        for key, value in (("tracks", 1_000_000), ("tracks", 23), ("events", 27),
                           ("resolved", 26), ("accepted_digest", "changed")):
            path.write_text(json.dumps(dict(data, final={**data["final"], key:value})))
            with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, "final replay"):
                run93_sets.verify(self.output, self.source)
        path.write_text(json.dumps(data))
        self.assertEqual(run93_sets.verify(self.output, self.source)["sets"], 1)

        meta = dict(sourceRunID=self.source.name, runNumber=93, trackSetID=0, firstTF=0, count=5,
                    initialCalibrationID=coord.v0, appliedCalibrationID=tail["calibration_id"],
                    alignmentStatus="INCOMPLETE", alignmentIteration=0, geometryHash=data["geometry_hash"],
                    sourceWireSHA256=tail["wire_sha256"], maskSHA256=data["mask_sha256"],
                    events=26, resolvedTracks=25, acceptedTracks=24, acceptedDigest=tail["accepted_digest"])
        root = MagicMock()
        file = root.TFile.Open.return_value.__enter__.return_value
        file.TestBit.return_value = False
        file.Get.return_value.GetString.side_effect = lambda: json.dumps(meta)
        with patch.dict("sys.modules", ROOT=root):
            self.assertEqual(run93_sets.verify(self.output, self.source, check_root=True)["sets"], 1)
            file.Get.assert_called_once_with("MosaixTrackSet")
            for key in ("acceptedTracks", "resolvedTracks", "events", "acceptedDigest", "geometryHash"):
                with self.subTest(key=key), patch.dict(meta, {key:0}), self.assertRaisesRegex(ValueError, "ROOT"):
                    run93_sets.verify(self.output, self.source, check_root=True)

        # Legacy progress did not duplicate the events, resolved count and digest.
        for key in ("events", "resolved", "accepted_digest"):
            del tail[key]
        (coord.root/"progress.json").write_text(json.dumps(coord.progress))
        self.assertEqual(run93_sets.verify(self.output, self.source)["sets"], 1)

    def test_old_worker_does_not_rewind_newer_stable(self):
        a_started, c_started, a_done = (threading.Event() for _ in range(3))
        def controlled(*args, **kw):
            if not kw.get("final"):
                if kw["set_id"] == 0:
                    a_started.set()
                    self.assertTrue(c_started.wait(5))
                if kw["set_id"] == 1:
                    self.assertTrue(a_started.wait(5))
                if kw["set_id"] == 2:
                    c_started.set()
                    self.assertTrue(a_done.wait(5))
            return self.replay(*args,**kw)
        with patch.object(runner.set_replay,"replay",controlled), \
             patch.object(runner.set_fit,"fit_set",return_value=self.fit()):
            coord = runner.Coordinator(self.source,self.output,tracks=1,jobs=2,search_cut=15.)
            worker = coord.worker
            def run(row):
                worker(row)
                if row["set_id"] == 0:
                    a_done.set()
            coord.worker = run
            a,b,c,d,e = coord.process()["sets"]
        self.assertEqual(a["initial_id"],b["initial_id"])
        self.assertEqual(c["initial_id"],b["calibration_id"])
        self.assertNotIn(a["calibration_id"],[d["initial_id"],e["initial_id"]])
        self.assertEqual(coord.latest[1],e["calibration_id"])

    def test_verified_acquisition_end_does_not_cancel_final_replay(self):
        # Reach EOS while the first fit is still running. Nothing converges.
        coord = runner.Coordinator(self.source, self.output, tracks=2, jobs=1, iterations=1)
        def solve(*args, **kwargs):
            if not runner.source_closed(self.source):
                write_json(self.source/"verification.json", dict(run_id=self.source.name, passed=True))
            return self.fit("update", .001)

        with patch.object(runner.set_replay, "replay", self.replay), \
             patch.object(runner.set_fit, "fit_set", side_effect=solve) as fit:
            progress = coord.process(finished=lambda: runner.source_closed(self.source))
        self.assertEqual(progress["state"], "COMPLETED")
        self.assertEqual(fit.call_count, 2)
        final = [r for r in self.calls if r.get("final")]
        self.assertEqual([r["status"] for r in final], ["NOT_CONVERGED"]*2 + ["INCOMPLETE"])
        self.assertEqual([r["count"] for r in final], [2, 2, 1])
        self.assertTrue(all(r["initial_id"] == coord.v0 for r in final))
        self.assertEqual(run93_sets.verify(self.output, self.source)["stable"], 0)

    def test_rejection_and_iteration_limit_roll_back(self):
        for outcome in ("rejected","update"):
            with patch.object(runner.set_replay,"replay",self.replay), \
                 patch.object(runner.set_fit,"fit_set",side_effect=[
                     self.fit("update",.02),self.fit(outcome,.02)]):
                coord = runner.Coordinator(self.source,self.output/outcome,tracks=1,
                                           iterations=2,search_cut=15.)
                row, = coord.process(first_only=True)["sets"]
            self.assertEqual(row["status"],"NOT_CONVERGED")
            self.assertNotIn("candidate_iteration", row)
            self.assertEqual(self.calls[-1]["iteration"], 0)
            self.assertEqual(coord.latest[0],-1)
            self.assertEqual(self.calls[-1]["geometry"],read(self.geometry))

    def test_save_best_retracked_geometry_for_this_set_only(self):
        def replay(*args, **kw):
            result = self.replay(*args, **kw)
            value = (6., 3., 4.)[kw["iteration"]]
            return dict(result, chi2_ndf=10-value, residual_um=10*value)
        with patch.object(runner.set_replay, "replay", replay), patch.object(
                runner.set_fit, "fit_set", side_effect=[self.fit("update", .02),
                self.fit("update", .02), self.fit("rejected"), self.fit("unobservable")]):
            coord = runner.Coordinator(self.source, self.output, tracks=2, jobs=1)
            first, second, tail = coord.process()["sets"]
        self.assertEqual(first["status"], "NOT_CONVERGED")
        self.assertEqual(first["candidate_iteration"], 1)
        self.assertEqual(self.calls[3]["iteration"], 1)
        self.assertEqual(self.calls[3]["geometry"], self.calls[1]["geometry"])
        self.assertNotEqual(self.calls[3]["geometry"], self.calls[2]["geometry"])
        self.assertEqual(coord.latest[0], -1)
        self.assertEqual(second["initial_id"], first["initial_id"])
        self.assertEqual(tail["initial_id"], first["initial_id"])
        self.assertEqual(run93_sets.verify(self.output, self.source)["stable"], 0)
        self.assertEqual(len(list(self.output.rglob("*.root"))), 3)
        receipt = coord.root/"set-000000/calibration.json"
        data = read(receipt)
        data["final"]["accepted_digest"] = "changed"
        receipt.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "Provisional"):
            run93_sets.verify(self.output, self.source)

    def test_mismatch_never_published(self):
        def inconsistent(*args, **kw):
            result = self.replay(*args, **kw)
            if kw.get("final"):
                result["accepted_digest"] = "changed"
            return result
        for outcome in ("stable", "rejected", "unobservable"):
            with self.subTest(outcome=outcome), \
                 patch.object(runner.set_replay, "replay", inconsistent), \
                 patch.object(runner.set_fit, "fit_set", return_value=self.fit(outcome)):
                coord = runner.Coordinator(self.source, self.output/outcome, tracks=1, search_cut=15.)
                with self.assertRaisesRegex(ValueError, "selected iteration"):
                    coord.process(first_only=True)
                self.assertEqual(coord.progress["state"], "FAILED")
                self.assertFalse((coord.root/"set-000000").exists())

    def test_partial_live_line_and_ordered_boundary(self):
        self.rows([1,1,1])
        path = self.source/"mille/events.jsonl"
        data = path.read_bytes()
        path.write_bytes(data[:-7])
        ready = threading.Event()
        def finish():
            with path.open("ab") as out:
                out.write(data[-7:])
            ready.set()
        stream = intervals(self.source,1,finished=ready.is_set)
        self.assertEqual(next(stream)["first_tf"],0)
        self.assertEqual(next(stream)["first_tf"],1)
        timer = threading.Timer(.03,finish)
        timer.start()
        self.addCleanup(timer.join)
        last, = stream
        self.assertEqual(last["first_tf"],2)

    def test_cannot_publish_a_lost_axis(self):
        proposal = dict(self.fit("update",.01),stage=3,next_stage=3,
                        metrics=dict(damping=1.,sigma_scale=40.))
        with patch.object(runner.set_replay,"replay",self.replay), \
             patch.object(runner.set_fit,"fit_set",side_effect=[
                 proposal, self.fit()]):
            coord = runner.Coordinator(self.source,self.output,tracks=1,search_cut=150.)
            row, = coord.process(first_only=True)["sets"]
        self.assertEqual([s["cut"] for s in row["history"]],[150.,150.])
        self.assertIn("no longer observable",row["reason"])
        self.assertEqual(row["status"],"NOT_CONVERGED")
        self.assertEqual(self.calls[-1]["geometry"],read(self.geometry))

    def test_final_replay_uses_same_tracking_settings(self):
        with patch.object(runner.set_replay,"replay",self.replay), \
             patch.object(runner.set_fit,"fit_set",return_value=self.fit()):
            runner.Coordinator(self.source,self.output,tracks=1).process(first_only=True)
        self.assertEqual([s["cut"] for s in self.calls],[10000.,10000.])
        self.assertEqual([s.get("final",False) for s in self.calls],[False,True])
        self.assertEqual(run93_sets.verify(self.output,self.source,first_only=True)["stable"],1)

    def test_insufficient_data_does_not_trigger_another_cut(self):
        with patch.object(runner.set_replay, "replay", self.replay), \
             patch.object(runner.set_fit, "fit_set", return_value=self.fit("unobservable")) as solve:
            coord = runner.Coordinator(self.source, self.output, tracks=1, search_cut=1200.)
            row, = coord.process(first_only=True)["sets"]
        solve.assert_called_once()
        self.assertEqual(row["status"], "NOT_CONVERGED")
        self.assertIn("unobservable", row["reason"])
        self.assertEqual(len(row["history"]), 1)
        self.assertEqual([s["cut"] for s in self.calls], [1200., 1200.])
        self.assertEqual(self.calls[-1]["geometry"], read(self.geometry))
        self.assertTrue(self.calls[-1]["final"])
        self.assertNotIn("candidate_iteration", row)
        self.assertEqual(run93_sets.verify(self.output, self.source, first_only=True)["stable"], 0)
        receipt = coord.root/"set-000000/calibration.json"
        data = read(receipt)
        data["final"]["accepted_digest"] = "changed"
        receipt.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "Rollback"):
            run93_sets.verify(self.output, self.source, first_only=True)

    def test_cleanup_only_owned_verified_capture(self):
        with patch.object(runner.set_replay,"replay",self.replay), \
             patch.object(runner.set_fit,"fit_set",return_value=self.fit()):
            runner.Coordinator(self.source,self.source,tracks=1,search_cut=15.).process()
        write_json(self.base/"workflow.json",dict(sets=dict(debug=False)))
        write_json(self.base/"configured.json",dict(run_id=self.source.name))
        write_json(self.source/"verification.json",dict(passed=True,selected=5))
        write_json(self.source/"termination.json",dict(exit_code=0))
        with self.assertRaises(ValueError):
            run93_sets.compact(self.base,self.source)
        self.assertTrue(self.source.is_dir())
        for name in ("monitor.html", "alignment.html", "summary.json"):
            (self.base/name).write_text("test")
        for item in ("tracks.jsonl", "tracks.jsonl.attempts.zlib"):
            (self.source/item).write_text(item)
        sibling = self.source.parent/"run-93-other"
        sibling.mkdir()
        from visualization.mosaix.archive import SavedMonitor
        saved = SavedMonitor(self.source.name, 5, digest(self.base/"monitor.html"))
        for invalid in (None, saved._replace(timeframes=4), saved._replace(run_id=sibling.name),
                        saved._replace(sha256="0"*64)):
            with self.assertRaisesRegex(ValueError, "monitoring archive"):
                run93_sets.compact(self.base, self.source, monitor=invalid)
            self.assertTrue((self.source/"tracks.jsonl").exists())
            self.assertFalse((self.base/"acquisition").exists())
        run93_sets.compact(self.base, self.source, monitor=saved)
        self.assertTrue(sibling.exists())
        for item in ("tracks.jsonl", "tracks.jsonl.attempts.zlib"):
            self.assertEqual((self.base/"acquisition"/item).read_text(), item)
        self.assertEqual(run93_sets.verify(self.base, self.base)["stable"], 5)
        self.assertFalse(self.source.exists())
        self.assertEqual(len(list((self.base/"set_alignment").glob("*/reconstructed.root"))),5)

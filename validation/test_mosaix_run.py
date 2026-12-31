"""The generic launcher works without a prior run, reference output or named preset."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest

from calibration import mosaix_run as launcher
from calibration import mosaix_run_control as rc
from mosaixReplayer.mxcr_export import header
from research_common import REPO, write_json


class RunTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.profile = self.root/"config.json"
        self.folder = self.root/"capture"
        self.folder.mkdir()
        self.geometry = json.loads((REPO/"geometry/mosaix/development.json").read_bytes())
        self.geometry["layer_x_mm"] = [200, 240, 295, 347, 401, 480]
        write_json(self.root/"geometry.json", self.geometry)
        self.cfg = dict(run=105, geometry="geometry.json", inputs=dict(files="{plane:02d}_{run}.mxcr"))

    def args(self, *extra):
        self.profile.write_text(json.dumps(self.cfg))
        return launcher.arguments(["--config", str(self.profile), *extra])

    def files(self, run=105, n=6, cycles=2000):
        for i in range(n):
            (self.root/f"{i:02d}_{run}.mxcr").write_bytes(header(dict(
                source=dict(chip_name=f"chip{i}"),
                acquisition=dict(clock_hz=40_000_000, sync_interval_cycles=cycles))))

    def test_live_snapshots_and_compact_diagnostics(self):
        self.files()
        config, _, _ = launcher.prepare(self.args(), self.folder)
        params = rc._parameters(config, self.folder)
        self.assertEqual(params["MosaixMonitoring:fullSnapshotEvery"], 10)
        self.assertEqual(params["mosaix_tracking_audit:diagnostics"], "sidecar")
        self.cfg["full_snapshot_every"] = 3
        self.folder = self.root/"debug"
        self.folder.mkdir()
        config, _, _ = launcher.prepare(self.args("--debug", "--full-snapshot-every", "1"), self.folder)
        params = rc._parameters(config, self.folder)
        self.assertEqual(params["MosaixMonitoring:fullSnapshotEvery"], 1)
        self.assertNotIn("mosaix_tracking_audit:diagnostics", params)
        for invalid in (0, True, 1.1, 33):
            self.cfg["full_snapshot_every"] = invalid
            self.folder = self.root/f"invalid-{invalid}"
            self.folder.mkdir()
            with self.assertRaises(ValueError):
                launcher.prepare(self.args(), self.folder)

    def test_configured_examples_are_frozen_and_scoped_to_the_run(self):
        examples = [[0, 0], [91, 2]]
        self.cfg["monitoring"] = dict(example_events=examples)
        self.files()
        launcher.prepare(self.args(), self.folder)
        saved = rc.configure(self.folder/"run.json")
        self.assertEqual(saved["manifest"]["config"]["monitoring"]["example_events"], examples)
        self.files(run=106)
        new = self.root/"other"
        new.mkdir()
        config, _, _ = launcher.prepare(self.args("--run", "106"), new)
        self.assertNotIn("example_events", config["monitoring"])
        for i, invalid in enumerate((None, [True], [[-1, 1]], [[0, 0.2]], [[0, True]], [[2]], [[2, 1], [2, 1]])):
            self.cfg["monitoring"]["example_events"] = invalid
            folder = self.root/f"invalid-{i}"
            folder.mkdir()
            with self.assertRaises(ValueError):
                launcher.prepare(self.args(), folder)

    def test_setup_paths_and_run_specific_mask(self):
        self.files()
        self.files(run=106)
        run_dir = self.root/"presets"
        run_dir.mkdir()
        self.profile = run_dir/"run.json"
        write_json(self.root/"setup.json", {k: v for k, v in self.cfg.items() if k != "run"})
        pixels = [dict(layer=0, tile=1, column=2, row=3)]
        write_json(run_dir/"mask.json", pixels)
        self.cfg = dict(setup="../setup.json", run=105, mask="mask.json",
                        monitoring=dict(example_events=[[3, 1]]))
        for name, options, masked in (("preset", [], True),
                                      ("other", ["--run", "106"], False),
                                      ("explicit", ["--run", "106", "--mask", str(run_dir/"mask.json")], True)):
            with self.subTest(name=name):
                folder = self.folder/name
                folder.mkdir()
                c, _, _ = launcher.prepare(self.args(*options), folder)
                self.assertEqual(launcher.read(folder/"pixel_mask.json"), pixels if masked else [])
                self.assertEqual("example_events" in c["monitoring"], name == "preset")
                self.assertEqual(launcher.read(folder/"geometry.json"), {**self.geometry, "updates": [{}]})
                source = launcher.read(folder/"inputs.json")["sources"][0]
                self.assertEqual(Path(source["file"]), self.root/f"00_{c['run_number']}.mxcr")

    def test_setup_rejects_nested_or_ambiguous_profiles(self):
        self.cfg = dict(setup="setup.json", run=105)
        for extra in (dict(setup="config.json"), dict(run=106), dict(mask="other.json"), dict(monitoring={})):
            (self.root/"setup.json").write_text(json.dumps(dict(geometry="geometry.json", **extra)))
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, "shared setup"):
                launcher.prepare(self.args("--live"), self.folder)
        for invalid in (dict(setup=""), dict(setup=None), dict(setup="setup.json", geometry="other.json")):
            self.cfg = dict(run=105, **invalid)
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                launcher.prepare(self.args("--live"), self.folder)

    def test_measured_setup_does_not_carry_run93_selection_into_another_run(self):
        def freeze(profile, *options):
            args = launcher.arguments(["--config", str(REPO/"configs"/profile), "--live", *options])
            with tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                c, workflow, _ = launcher.prepare(args, folder)
                return (launcher.read(folder/"planes.json"), launcher.read(folder/"geometry.json"), workflow,
                        launcher.read(folder/"pixel_mask.json"), c["monitoring"].get("example_events", []))

        original = freeze("run93.json")
        shared = freeze("kek_december.json", "--run", "106")
        self.assertEqual(original[0]["daq_planes"], [1, 0, 2, 6, 3, 4])
        self.assertEqual(original[:3], shared[:3])
        self.assertEqual(original[3], launcher.read(REPO/"configs/run93_mask.json"))
        self.assertEqual(len(original[4]), 14)
        self.assertEqual(shared[3:], ([], []))
        self.assertEqual(freeze("run93.json", "--run", "106"), shared)

    def test_refresh_intervals(self):
        self.files()
        self.cfg["refresh_seconds"] = {"quality": 7, "hits": 2}
        _, workflow, _ = launcher.prepare(self.args("--refresh", "hits=4"), self.folder)
        self.assertEqual(workflow["refresh_seconds"], {"quality": 7, "hits": 4})
        for invalid in ({"misspelled": 2}, {"hits": 0}, {"events": True}, {"tracks": 0.25}):
            self.cfg["refresh_seconds"] = invalid
            with self.assertRaises(ValueError):
                launcher.prepare(self.args(), self.folder)

    def test_new_run_from_headers_only(self):
        self.files(run=106, cycles=1000)
        self.cfg.update(integration_window_ps=25_000_000,
                        tracking=dict(chi2_cut_off=202, beam_q_over_p=-.5),
                        unfolder=dict(max_residual=6, max_initial_slope=.3),
                        sets=dict(tracks=11, min_layers=6, policy=dict(min_common=20)))
        args = self.args("--run", "106", "--tracks", "17", "--jobs", "1",
                         "--workers", "2")
        with redirect_stdout(StringIO()):
            self.assertEqual(launcher.preflight(args), 106)
        c, w, mounts = launcher.prepare(args, self.folder)
        self.assertEqual(mounts.count("--mxcr-input"), 6)
        self.assertEqual(launcher.read(self.folder/"planes.json")["sources"][5]["file"], "/mxcr/5.mxcr")
        self.assertEqual(c["alignment"]["accepted_tracks_per_batch"], 17)
        self.assertEqual(c["workers"], 2)
        self.assertEqual(c["unfolder"]["search_time_ns"], 25000)
        self.assertEqual(c["tracking"]["recovery"], "1")
        saved = rc.configure(self.folder/"run.json")
        run = self.folder/"runs"/saved["run_id"]
        rc._validate_frozen(run, saved)
        self.assertNotIn("min_layers", launcher.read(run/"alignment.json"))
        self.assertEqual(launcher.read(run/"pixel_mask.json"), [])
        cmd = launcher.commands(self.folder, run, c, w)
        self.assertIn("--trigger-synchronized", cmd["replay_args"])
        self.assertIn("--compact-stream", cmd["builder_args"])
        self.assertIn("--follow", cmd["worker_args"])
        self.assertNotIn("--nominal", cmd["worker_args"])
        self.assertEqual(cmd["builder_args"][cmd["builder_args"].index("--run-number")+1], "106")
        worker = launcher.Coordinator(run, run, **w["sets"], policy=launcher.read(self.folder/"policy.json"))
        self.assertEqual(worker.settings["tracks"], 17)
        self.assertEqual(worker.settings["search_cut"], 202)
        self.assertEqual(worker.settings["seed_mm"], 6)
        self.assertEqual(worker.settings["policy"]["min_common"], 20)
        self.assertEqual(worker.start["layer_x_mm"], self.geometry["layer_x_mm"])

    def test_five_layer_auto_and_no_implicit_recovery(self):
        self.files(n=5)
        self.cfg.update(active_layers=list(range(5)))
        c, w, _ = launcher.prepare(self.args(), self.folder)
        saved = rc.configure(self.folder/"run.json")
        self.assertEqual(saved["manifest"]["expected_active_layer_mask"], 31)
        self.assertIsNone(w["sets"])
        self.assertNotIn("recovery", c["tracking"])
        self.assertIsNone(launcher.commands(self.folder, self.root, c, w)["worker_args"])
        self.cfg.update(sets=dict(tracks=10))
        with redirect_stdout(StringIO()):
            self.assertEqual(launcher.preflight(self.args()), 105)

    def test_physical_layer_counts_and_native_settings(self):
        for n in (4, 5, 6, 7):
            geometry = dict(self.geometry, layer_x_mm=[200 + i*50 for i in range(n)])
            (self.root/"geometry.json").write_text(json.dumps(geometry))
            self.files(n=n)
            for recovery in ("0", "1"):
                with self.subTest(layers=n, recovery=recovery), tempfile.TemporaryDirectory() as tmp:
                    self.cfg.update(tracking=dict(recovery=recovery, min_seed_layers=3, min_track_layers=4),
                                    sets=dict(tracks=100, fixed_layers=[]))
                    folder = Path(tmp).resolve()
                    c, workflow, _ = launcher.prepare(self.args(), folder)
                    self.assertEqual(c["active_layers"], list(range(n)))
                    self.assertEqual(c["alignment"]["min_layers"], max(4, n-1))
                    self.assertEqual(c["alignment"]["max_outliers"], int(n > 4))
                    state = rc.configure(folder/"run.json")
                    run = folder/"runs"/state["run_id"]
                    rc._validate_frozen(run, state)
                    params = state["manifest"]["parameters"]
                    self.assertEqual(params["MosaixTimeframeSplitter:tracking_layer_mask"], (1 << n)-1)
                    self.assertEqual(params["MosaixTracking:MosaixAlignmentTrackSelection:requiredLayerMask"], (1 << n)-1)
                    self.assertEqual(params.get("MosaixSplitting:layerCount", 6), n)
                    self.assertEqual(params["MosaixTracking:MosaixCKF:NumMeasurementsMin"], 4)
                    self.assertEqual(params["MosaixTimeframeSplitter:min_track_hits"], 3)
                    self.assertEqual(launcher.read(run/"alignment.json")["target_layers"], list(range(n)))
                    launcher.Coordinator(run, run, **workflow["sets"], policy=launcher.read(folder/"policy.json"))

    def test_sparse_tracking_with_fixed_references(self):
        self.cfg.update(tracking=dict(recovery="1", layers=[0, 2, 3, 4, 5]),
                        sets=dict(fixed_layers=[0, 5], min_layers=4, require_endpoints=True, max_outliers=1))
        config, workflow, _ = launcher.prepare(self.args("--live"), self.folder)
        saved = rc.configure(self.folder/"run.json")
        run = self.folder/"runs"/saved["run_id"]
        manifest = saved["manifest"]
        self.assertEqual(manifest["expected_active_layer_mask"], 63)
        self.assertEqual(manifest["parameters"]["MosaixTimeframeSplitter:tracking_layer_mask"], 61)
        model = launcher.read(run/"alignment.json")
        self.assertEqual(model["active_layers"], [0, 2, 3, 4, 5])
        self.assertEqual(model["target_layers"], [2, 3, 4])
        self.assertEqual(model["min_layers"], 4)
        self.assertEqual(config["alignment"]["fixed_layers"], [0, 5])
        launcher.Coordinator(run, run, **workflow["sets"], policy=launcher.read(self.folder/"policy.json"))

    def test_layer_thresholds_rejected_before_start(self):
        for extra in (dict(tracking=dict(min_track_layers=6)), dict(tracking=dict(min_seed_layers=2)),
                      dict(tracking=dict(min_seed_layers=4), unfolder=dict(min_track_hits=3)),
                      dict(sets=dict(min_layers=3)), dict(sets=dict(min_layers=6)),
                      dict(sets=dict(min_layers=5, require_endpoints=True, max_outliers=1)),
                      dict(sets=dict(min_layers=4, require_endpoints=False, max_outliers=1)),
                      dict(sets=dict(fixed_layers=[0, 5])), dict(sets=dict(fixed_layers=[0, 0]))):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.cfg = dict(run=151, active_layers=list(range(5)), geometry="geometry.json", **extra)
                launcher.preflight(self.args("--live"))

    def test_snapshot_settings(self):
        def monitoring(*arguments):
            with tempfile.TemporaryDirectory() as directory:
                c, _, _ = launcher.prepare(self.args("--live", *arguments), Path(directory))
                return c["monitoring"]

        self.assertNotIn("snapshot_interval_seconds", monitoring())
        self.cfg.update(snapshot_interval_seconds=7, snapshot_timing=True)
        configured = monitoring()
        self.assertEqual(configured["snapshot_interval_seconds"], 7)
        self.assertIs(configured["snapshot_timing"], True)
        override = monitoring("--snapshot-interval-seconds", "4.5")
        self.assertEqual(override["snapshot_interval_seconds"], 4.5)
        with self.assertRaisesRegex(ValueError, "snapshot_interval_seconds"):
            monitoring("--snapshot-interval-seconds", "nan")

    def test_live_ports_and_hit_correlation(self):
        self.cfg.update(sync_mode="hit-correlation", reference_layer=3, tf_width_us=450)
        c, w, ports = launcher.prepare(self.args("--live"), self.folder)
        cmd = launcher.commands(self.folder, self.root, c, w)
        self.assertEqual(ports[:2], ["--mxcr-port", "5600"])
        self.assertIsNone(cmd["replay_args"])
        self.assertNotIn("--skip-reversed-stf", cmd["builder_args"])
        self.assertIn("450", cmd["builder_args"])
        self.assertEqual(launcher.read(self.folder/"planes.json")["layers"][0]["endpoint"], "tcp://0.0.0.0:5600")
        self.assertNotIn("sources", launcher.read(self.folder/"planes.json"))

    def test_invalid_combinations_fail_before_launch(self):
        for options in (dict(unused=1), dict(sets=dict(tracks=0)), dict(sets=dict(job=1)),
                        dict(sync_mode="hit-correlation", tf_width_us=20),
                        dict(sync_mode="hit-correlation", skip_reversed_stf=True),
                        dict(inputs=dict(first_port=5554)), dict(sets=dict(seconds=.000001)),
                        dict(tracking=dict(recovery="invalid")), dict(run=2**31),
                        dict(wire_segment_tfs=0), dict(wire_segment_tfs=-1),
                        dict(unfolder=dict(event_identification="track")), dict(unfolder=dict(search_window_range=2)),
                        dict(unfolder=dict(min_track_hits=3)), dict(sets=dict(mode="yz")),
                        dict(tracking=dict(recovery="seeds")), dict(tracking=dict(recovery="backward"))):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.cfg = dict(run=106, geometry="geometry.json") | options
                launcher.preflight(self.args("--live"))

    def test_arbitrary_start_and_inactive_layer_exclusions(self):
        builder = self.folder/"builder"
        builder.mkdir()
        (builder/"subtf-windows.jsonl").write_text(json.dumps(
            dict(timeframe_id=0, sync=dict(trigger_ids=[103,104])))+"\n")
        excluded = dict(kind="skipped_reversed_stf", trigger_ids=[104,105],
                        reversed_layers=[2], dropped_layers=list(range(5)))
        (builder/"audit.jsonl").write_text(json.dumps(excluded)+"\n")
        (self.root/"replay.log").write_text('Progress\n{"common_trigger_rounds":3}\n')
        config = dict(active_layers=list(range(5)), run_number=106, integration_window_ps=50_000_000)
        workflow = dict(sync_mode="periodic-trigger", sets=None, live=False)
        report = dict(tracks=15, selected=10)
        transport = dict(frames=1, skipped_reversed_stf=1, counters={}, integration_window_ps=50_000_000)
        args = (self.root, self.folder, config, workflow, report, transport)
        self.assertEqual(launcher.verify(*args)["excluded_trigger_ids"], [104])
        config["active_layers"].append(5)
        with self.assertRaisesRegex(RuntimeError, "all-layer"):
            launcher.verify(*args)

    def test_trigger_ids_must_form_one_chain_including_audited_gaps(self):
        builder = self.folder/"builder"
        builder.mkdir()
        audit = builder/"audit.jsonl"
        audit.write_text(json.dumps(dict(kind="trigger_id_gap", trigger_ids=[104, 108]))+"\n"
                         + json.dumps(dict(kind="unchanged_boundary", trigger_ids=[108, 109]))+"\n")
        replay = dict(common_trigger_rounds=5, incomplete_trigger_rounds=0,
                      sources=[dict(first_trigger_id=103, last_trigger_id=110)]*6)
        (self.root/"replay.log").write_text(json.dumps(replay, indent=2))
        transport = dict(frames=2, counters=dict(trigger_id_gap=1, unchanged_boundary=1),
                         integration_window_ps=50_000_000)
        config = dict(active_layers=list(range(6)), run_number=106, integration_window_ps=50_000_000)
        args = (self.root, self.folder, config, dict(sync_mode="periodic-trigger", sets=None, live=False),
                dict(tracks=15, selected=10), transport)

        def record(ids):
            (builder/"subtf-windows.jsonl").write_text("".join(json.dumps(
                dict(timeframe_id=i, sync=dict(trigger_ids=[t, t+1])))+"\n" for i, t in enumerate(ids)))

        record([103, 109])
        self.assertEqual(launcher.verify(*args)["timeframes"], 2)
        for ids in ([103, 110], [109, 103], [103, 108], [102, 103]):
            with self.subTest(ids=ids), self.assertRaises(RuntimeError):
                record(ids)
                launcher.verify(*args)
        record([103, 109])
        transport["counters"] = dict(trigger_id_gap=2)
        with self.assertRaises(RuntimeError):
            launcher.verify(*args)

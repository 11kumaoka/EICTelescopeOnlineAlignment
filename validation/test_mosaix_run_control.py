import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from calibration import mosaix_run_control as rc


class ConfigureTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "runs"
        self.file = self.base / "input.json"
        self.c = json.loads((rc.REPO / "calibration/config/mosaix_run_example.json").read_text())
        self.c["output_directory"] = str(self.root)
        self.write()

    def write(self):
        self.file.write_text(json.dumps(self.c))

    def invalid(self, key, values):
        for value in values:
            with self.subTest(value=value):
                self.c[key] = value
                self.write()
                with self.assertRaises(ValueError):
                    rc.configure(self.file)
                self.assertFalse(self.root.exists())

    def test_number(self):
        self.invalid("run_number", [-1, 0, True, 1.5, "42", 2**31])

    def test_geometry(self):
        bad = self.base / "invalid.json"
        bad.write_text("{}")
        self.invalid("geometry", [dict(config=str(bad), pose="nominal"),
                                  dict(config=str(self.base / "missing"), pose="nominal"),
                                  dict(self.c["geometry"], pose="missing")])

    def test_endpoint(self):
        self.invalid("endpoint", ["udp://*:5555", "tcp://127.0.0.1:0", "tcp://*:65536",
                                  "tcp://999.0.0.1:5", "tcp://*:5/path", None])

    def test_layers(self):
        self.invalid("active_layers", [[], [0, 1], [0, 1, 1], [0, 1, 6], [True, 0, 2],
                                       [-1, 0, 1], [1, 2, 3]])

    def test_workers(self):
        self.invalid("workers", [0, -1, 257, True, "4", 1.1])

    def test_timeframe_selection(self):
        key = "MosaixTimeframeSelection:max_raw_hits_per_tf"
        self.assertEqual(rc._parameters(self.c, self.root)[key], 0)
        self.c.pop("max_raw_hits_per_tf")
        rc._validate(self.c)
        self.assertNotIn(key, rc._parameters(self.c, self.root))
        self.invalid("max_raw_hits_per_tf", [-1, 2**31, True, 1.5, "1000", None])
        self.c["max_raw_hits_per_tf"] = 1000
        self.write()
        saved = rc.configure(self.file)
        self.assertEqual(saved["manifest"]["parameters"][key], 1000)

    def test_window_period(self):
        source = "telescope_zmq_source:integration_window_ps"
        self.assertNotIn(source, rc._parameters(self.c, self.root))
        self.invalid("integration_window_ps", [False, -1, 0, 1.5, 2**32 + 2, "50000000"])
        self.c["integration_window_ps"] = 25_000_500
        self.write()
        state = rc.configure(self.file)
        rc._validate_frozen(self.root / state["run_id"], state)
        params = state["manifest"]["parameters"]
        self.assertEqual(params[source], 25_000_500)
        self.assertEqual(params["MosaixTimeframeSplitter:timeResolution_MOSAIX"], 25_000.5)
        self.assertEqual(params["MosaixSplitting:MosaixHitReconstruction:timeResolution"], 25_000.5)
        run = self.root / state["run_id"]
        state.update(endpoint=self.c["endpoint"], receiver={"pid": 77})
        ready = dict(schema="telescope-zmq-source-ready-v1", pid=77, run_id=run.name,
                     run_number=state["run_number"], bound_endpoint=state["endpoint"],
                     protocol="ack-v3", flatbuffer_identifier="MXTF", payload_encoding="mxtf-flatbuffers")
        rc._save(run / "ready.json", dict(ready, integration_window_ps=50_000_000))
        with self.assertRaisesRegex(ValueError, "Invalid ready"):
            rc._receipt(run, state, "ready")
        rc._save(run / "ready.json", dict(ready, integration_window_ps=25_000_500))
        rc._receipt(run, state, "ready")
        self.c["alignment"]["max_set_seconds"] = 1
        with self.assertRaisesRegex(ValueError, "max_set_seconds"):
            rc._validate(self.c)

    def test_timed_or_single_file_parameters_are_for_archive_verification_only(self):
        self.c["monitoring"]["builder_acquisition"] = True
        self.c["workers"] = 1
        self.c["alignment"]["max_set_seconds"] = 1
        with self.assertRaisesRegex(ValueError, "max_set_seconds"):
            rc._validate(self.c)
        rc._validate(self.c, replay=True)
        self.assertEqual(rc._parameters(self.c, self.root)["MosaixMille:maxSetWindows"], 20000)
        del self.c["alignment"]["max_set_seconds"]
        self.c["wire_segment_tfs"] = 0
        with self.assertRaises(ValueError):
            rc._validate(self.c)
        rc._validate(self.c, replay=True)

    def test_pixel_mask_snapshot(self):
        source = self.base / "hot.json"
        key = "MosaixSplitting:MosaixHitReconstruction:pixel_mask_file"
        self.assertNotIn(key, rc._parameters(self.c, self.root))
        self.c["pixel_mask_file"] = str(source)
        self.write()
        pixel = dict(layer=5, tile=11, column=155, row=443)
        for bad in ({}, [dict(pixel, layer=6)], [dict(pixel, tile=-1)],
                    [dict(pixel, row=444)], [dict(pixel, column=True)], [dict(pixel, plane=5)]):
            source.write_text(json.dumps(bad))
            with self.assertRaises(ValueError):
                rc.configure(self.file)
        content = json.dumps([pixel], indent=2).encode()
        source.write_bytes(content)
        saved = rc.configure(self.file)
        run = self.root / saved["run_id"]
        frozen = run / "pixel_mask.json"
        self.assertEqual(frozen.read_bytes(), content)
        self.assertEqual(saved["manifest"]["sha256"][frozen.name], hashlib.sha256(content).hexdigest())
        self.assertEqual(saved["manifest"]["parameters"][key], str(frozen))
        source.unlink()
        rc._validate_frozen(run, rc._inspect(run))
        frozen.write_text("[]")
        with self.assertRaisesRegex(ValueError, "Snapshot mismatch"):
            rc._inspect(run)

    def test_event_identification(self):
        cfg = self.c["unfolder"]
        self.invalid("unfolder", [dict(cfg, event_identification="other"), dict(cfg, search_time_ns=0),
                                  dict(cfg, min_coincident_layers=7), dict(cfg, recovery_min_layers=6),
                                  dict(cfg, recovery_max_residual_z_mm=-1)])
        self.c["unfolder"] = dict(cfg, search_time_ns=55000)
        self.write()
        params = rc.configure(self.file)["manifest"]["parameters"]
        for name, value in self.c["unfolder"].items():
            self.assertEqual(params["MosaixTimeframeSplitter:" + name], value)
        self.c["unfolder"] = {"min_track_hits": 3, "search_window_range": 1}
        rc._validate(self.c)

    def test_switch(self):
        self.invalid("clustering", ["false", 1, None])

    def test_time_recovery_needs_enough_enabled_tracking_layers(self):
        from calibration import mosaix_run as launcher
        profile = dict(run=105, geometry=str(rc.REPO / self.c["geometry"]["config"]),
                       tracking=dict(layers=[0, 2, 3, 5]), unfolder=dict(recovery_min_layers=5))
        self.file.write_text(json.dumps(profile))
        args = launcher.arguments(["--config", str(self.file), "--live", "--check"])
        with self.assertRaisesRegex(ValueError, "recovery_min_layers=5.*4 tracking layers"):
            launcher.preflight(args)

        # A primary five-layer requirement remains usable via four-layer recovery.
        self.c["tracking"]["layers"] = [0, 2, 3, 5]
        rc._validate(self.c)
        self.c["unfolder"]["recovery_min_layers"] = 5
        with self.assertRaisesRegex(ValueError, "recovery_min_layers"):
            rc._validate(self.c)
        self.c["unfolder"]["event_identification"] = "track"
        rc._validate(self.c)
        self.c["tracking"].pop("layers")
        self.c["active_layers"] = list(range(5))
        self.c["unfolder"].update(event_identification="time", min_coincident_layers=6, recovery_min_layers=6)
        with self.assertRaisesRegex(ValueError, "recovery_min_layers=6.*5 tracking layers"):
            rc._validate(self.c)

    def test_any_five_of_six(self):
        alignment = self.c["alignment"]
        self.invalid("alignment", [dict(alignment, min_layers=x) for x in (3, 7, True, 5.0)])
        self.c["alignment"] = dict(alignment, min_layers=5)
        self.invalid("tracking", [dict(self.c["tracking"], layers=[0,1,2,4])])
        self.c["tracking"].pop("layers")
        self.write()
        saved = rc.configure(self.file)
        self.assertEqual(saved["manifest"]["parameters"]["MosaixTimeframeSplitter:tracking_layer_mask"], 63)
        model = json.loads((self.root / saved["run_id"] / "alignment.json").read_text())
        self.assertEqual(model["min_layers"], 5)
        self.assertEqual(model["fixed_layers"], [0,5])
        self.assertEqual(model["target_layers"], [1,2,3,4])

    def test_recovery_checks_layers_instead_of_run_number(self):
        self.c["run_number"] = 112
        tracking = self.c["tracking"]
        for mode in ("seeds", "backward", "1", "0"):
            tracking["recovery"] = mode
            rc._validate(self.c)
        self.invalid("tracking", [dict(tracking, recovery=mode) for mode in (True, 1, "unknown")])
        self.c["tracking"] = dict(tracking, recovery="1", layers=[0, 1, 2, 4, 5])
        rc._validate(self.c)
        self.c["tracking"].pop("layers")
        self.c["active_layers"] = list(range(5))
        rc._validate(self.c)
        self.c["tracking"]["recovery"] = "0"
        self.c["alignment"].update(accepted_tracks_per_batch=100, online=False)
        self.write()
        state = rc.configure(self.file)
        rc._validate_frozen(self.root / state["run_id"], state)

    def test_tracking_parameters(self):
        tracking = self.c["tracking"]
        unfolder = self.c["unfolder"]
        self.invalid("tracking", [dict(tracking, beam_q_over_p=x) for x in (False, 0, "1")])
        self.c["tracking"] = dict(tracking, beam_q_over_p=-0.2, recovery="1")
        self.invalid("unfolder", [dict(unfolder, max_initial_slope=x) for x in (True, -1, 0, "1")])
        self.c["unfolder"] = dict(unfolder, max_initial_slope=0.35)
        self.write()
        state = rc.configure(self.file)
        rc._validate_frozen(self.root / state["run_id"], state)
        params = state["manifest"]["parameters"]
        self.assertEqual(params["MosaixTimeframeSplitter:max_initial_slope"], 0.35)
        self.assertEqual(params["MosaixSplitting:MosaixSeeds:beamQOverP"], -0.2)

    def test_tracking_subset(self):
        tracking = self.c["tracking"]
        self.invalid("tracking", [dict(tracking, layers=x) for x in
                                  ([0,1,2], [0,1,1,5], [0,1,4,6], [0,1,2,False])])
        self.c["tracking"] = dict(tracking, layers=[0,1,2,4,5])
        self.write()
        saved = rc.configure(self.file)
        manifest = saved["manifest"]
        self.assertEqual(manifest["expected_active_layer_mask"], 63)
        self.assertEqual(manifest["parameters"]["MosaixTimeframeSplitter:tracking_layer_mask"], 55)
        self.assertEqual(manifest["parameters"]["MosaixTracking:MosaixAlignmentTrackSelection:requiredLayerMask"], 55)
        model = json.loads((self.root / saved["run_id"] / "alignment.json").read_text())
        self.assertEqual(model["fixed_layers"], [0,5])
        self.assertEqual(model["target_layers"], [1,2,4])

    def test_snapshot_parameters(self):
        monitoring = self.c["monitoring"]
        seconds = "MosaixMonitoring:snapshotIntervalSeconds"
        timing = "MosaixMonitoring:snapshotTiming"
        params = rc._parameters(self.c, self.root)
        self.assertNotIn(seconds, params)
        self.assertNotIn(timing, params)
        self.invalid("monitoring", [dict(monitoring, snapshot_interval_seconds=x)
                                    for x in (False, 0, -1, 0.0009, 86401, "2", None)])
        self.invalid("monitoring", [dict(monitoring, snapshot_timing=1), dict(monitoring, typo=True)])
        for value in (0.001, 86400):
            self.c["monitoring"] = dict(monitoring, snapshot_interval_seconds=value)
            rc._validate(self.c)
        self.c["monitoring"] = dict(monitoring, builder_acquisition=True,
                                    snapshot_interval_seconds=5.5, snapshot_timing=True)
        self.write()
        saved = rc.configure(self.file)
        rc._validate_frozen(self.root / saved["run_id"], saved)
        params = saved["manifest"]["parameters"]
        self.assertEqual(params[seconds], 5.5)
        self.assertEqual(params[timing], 1)

    def test_builder_acquisition(self):
        monitoring = self.c["monitoring"]
        key = "MosaixMonitoring:acquisitionLog"
        self.assertNotIn(key, rc._parameters(self.c, self.root))
        self.invalid("monitoring", [dict(monitoring, builder_acquisition=1)])
        self.c["monitoring"] = dict(monitoring, builder_acquisition=True)
        self.write()
        saved = rc.configure(self.file)
        run = self.root / saved["run_id"]
        self.assertEqual(saved["manifest"]["parameters"][key], str(run / "builder/acquisition.jsonl"))

    def test_corrupt_input(self):
        for raw in ('{', '{"a":1,"a":2}', '[]', '{"a":NaN}'):
            self.file.write_text(raw)
            with self.assertRaises(ValueError):
                rc.configure(self.file)

    def test_read_only(self):
        self.root.mkdir(mode=0o555)
        with self.assertRaises(PermissionError):
            rc.configure(self.file)

    def test_frozen(self):
        self.c.update(active_layers=[0, 1, 2, 4], clustering=False, workers=1)
        self.write()
        state = rc.configure(self.file)
        run = self.root / state["run_id"]
        self.file.write_text("broken")
        self.assertEqual(rc.status(self.root, run.name), state)
        m = state["manifest"]
        self.assertEqual(m["expected_active_layer_mask"], 23)
        self.assertEqual(m["resource"], "mosaix-mxtf-ack:tcp://127.0.0.1:5555")
        p = m["parameters"]
        self.assertEqual(p["telescope_zmq_source:run_number"], 42)
        self.assertEqual(p["telescope_zmq_source:run_id"], run.name)
        self.assertEqual(p["nthreads"], 1)
        self.assertEqual(p["MosaixSplitting:MosaixHitReconstruction:enableClustering"], 0)
        self.assertEqual(p["podio:output_file"], str(run / "reconstructed.root"))
        self.assertEqual(p["podio:output_collections"].split(","), list(rc.PODIO_COLLECTIONS))
        self.assertIn("MosaixTracks", rc.PODIO_COLLECTIONS)
        self.assertEqual(p["MosaixMille:versioned"], 1)
        self.assertEqual(p["MosaixMonitoring:trackEnabled"], 1)
        self.assertEqual(p["MosaixTimeframeSplitter:min_track_hits"], 3)
        self.assertEqual(p["MosaixTracking:MosaixCKF:Chi2CutOff"], 15)
        self.assertFalse((run / "mille").exists())

    def test_five_plane_alignment_snapshot(self):
        self.c["active_layers"] = [4, 3, 2, 1, 0]
        self.write()
        state = rc.configure(self.file)
        run = self.root / state["run_id"]
        rc._validate_frozen(run, state)
        params = state["manifest"]["parameters"]
        self.assertEqual(params["MosaixTracking:MosaixAlignmentTrackSelection:requiredLayerMask"], 31)
        config = run / "alignment.json"
        self.assertEqual(params["MosaixSplitting:alignmentConfig"], str(config))
        alignment = json.loads(config.read_text())
        self.assertEqual(alignment["fixed_layers"], [0, 4])
        self.assertEqual(alignment["target_layers"], [1, 2, 3])
        config.write_text("{}")
        with self.assertRaisesRegex(ValueError, "Snapshot mismatch"):
            rc.status(self.root, run.name)

    def test_installed_plane05(self):
        from geometry.mosaix.planes import inserted
        path = self.base / "plane06.json"
        path.write_text(json.dumps(inserted(375)))
        self.c["geometry"]["config"] = str(path)
        self.c["active_layers"] = list(range(5))
        self.write()
        subset = rc.configure(self.file)
        self.assertEqual(subset["manifest"]["daq_planes"], [0, 1, 2, 6, 3, 4])
        self.assertEqual(subset["manifest"]["expected_active_layer_mask"], 31)
        rc._validate_frozen(self.root/subset["run_id"], subset)
        self.c["run_number"] += 1
        self.c["active_layers"].append(5)
        self.write()
        state = rc.configure(self.file)
        self.assertEqual(state["manifest"]["daq_planes"], [0, 1, 2, 6, 3, 4])
        self.assertEqual(state["manifest"]["expected_active_layer_mask"], 63)
        rc._validate_frozen(self.root / state["run_id"], state)

    def test_duplicate_and_reprocess(self):
        first = rc.configure(self.file)["run_id"]
        marker = self.root / first / "reconstructed.root"
        marker.write_bytes(b"existing")
        with self.assertRaises(FileExistsError):
            rc.configure(self.file)
        second = rc.configure(self.file, reprocess_of=first)
        self.assertNotEqual(first, second["run_id"])
        self.assertEqual(second["manifest"]["reprocess_of"], first)
        self.assertEqual(marker.read_bytes(), b"existing")
        self.c["run_number"] += 1
        self.write()
        with self.assertRaises(ValueError):
            rc.configure(self.file, reprocess_of=first)

    def test_id_collision(self):
        with patch.object(rc.uuid, "uuid4", return_value=rc.uuid.UUID(int=1)):
            first = rc.configure(self.file)
            with self.assertRaises(FileExistsError):
                rc.configure(self.file, reprocess_of=first["run_id"])
            self.assertEqual(first, rc.status(self.root, first["run_id"]))

    def test_concurrent_cli(self):
        args = [sys.executable, "-B", "-m", "calibration.mosaix_run_control"]
        self.root.mkdir()
        with rc._lock(self.root, True):
            other = subprocess.run(args + ["configure", str(self.file)], capture_output=True)
            self.assertIn(b"temporarily unavailable", other.stderr)
            self.assertFalse(list(self.root.iterdir()))
        first = rc.configure(self.file)
        saved = subprocess.check_output(args + ["status", str(self.root), first["run_id"]])
        self.assertEqual(first, json.loads(saved))

    def test_interrupted_publication(self):
        replace = rc.os.replace

        def fail(src, dst):
            if dst.name == "state.json":
                raise OSError("injected failure")
            replace(src, dst)

        with patch.object(rc.os, "replace", fail), self.assertRaises(OSError):
            rc.configure(self.file)
        run, = self.root.iterdir()
        self.assertEqual(rc.status(self.root, run.name)["state"], "incomplete")
        with self.assertRaises(FileExistsError):
            rc.configure(self.file)

    def test_corrupt_snapshot(self):
        run = self.root / rc.configure(self.file)["run_id"]
        for name in ("manifest.json", "state.json", "geometry.xml", "environment.json"):
            path = run / name
            saved = path.read_bytes()
            path.write_bytes(b"{}")
            with self.assertRaises(ValueError):
                rc.status(self.root, run.name)
            path.write_bytes(saved)

    def test_nested_output_rejected(self):
        run = self.root / rc.configure(self.file)["run_id"]
        self.c["output_directory"] = str(run / "mille")
        self.write()
        with self.assertRaises(ValueError):
            rc.configure(self.file)
        self.assertFalse((run / "mille").exists())

    def test_independent_roots(self):
        first = rc.configure(self.file)
        self.c["output_directory"] = str(self.base / "other")
        self.write()
        second = rc.configure(self.file)
        self.assertNotEqual(first["run_id"], second["run_id"])
        self.assertEqual(first["run_number"], second["run_number"])

    def test_two_configures(self):
        args = [sys.executable, "-B", "-m", "calibration.mosaix_run_control", "configure", str(self.file)]
        processes = [subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(2)]
        results = [proc.communicate(timeout=30) for proc in processes]
        self.assertEqual(sorted(p.returncode for p in processes), [0, 2], results)
        run, = self.root.iterdir()
        self.assertEqual(rc.status(self.root, run.name)["state"], "configured")

    def test_incompatible_options(self):
        for key, value in (("tracking", {"chi2_cut_off": -1}),
                           ("alignment", {"accepted_tracks_per_batch": 0, "diagnostics": True}),
                           ("unfolder", {"min_track_hits": 7, "search_window_range": 1}),
                           ("monitoring", {"reference_layer": 6, "snapshots": True})):
            original = self.c[key]
            self.invalid(key, [value])
            self.c[key] = original

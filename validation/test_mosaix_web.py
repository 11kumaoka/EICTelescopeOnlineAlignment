"""HTTP boundary, shared supervision and display semantics for MOSAIX."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from calibration import mosaix_run_api as web
from calibration import mosaix_run_control as rc


class Quiet(web.Handler):
    def log_message(self, *args):
        pass


class WebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = web.ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.config = deepcopy(web.DEFAULT)
        self.config["output_directory"] = str(self.root)
        self.api = web.Controller([str(self.root)], [self.config["geometry"]["config"]], "http://localhost:8080/")
        self.server.api = self.api
        self.rid = "run-42-" + "a"*32
        self.run = self.root / self.rid
        self.path = "/api/0/runs/" + self.rid

    def request(self, path, body=None, **headers):
        client = HTTPConnection(*self.server.server_address, timeout=15)
        try:
            if body is None:
                client.request("GET", path, headers=headers)
            else:
                client.request("POST", path, json.dumps(body),
                               {"Content-Type": "application/json", "X-Mosaix": "1", **headers})
            response = client.getresponse()
            data = response.read()
            return response.status, json.loads(data) if response.getheader("Content-Type").startswith(
                "application/json") else data.decode()
        finally:
            client.close()

    def test_five_layers_cli_status(self):
        self.config.update(active_layers=[0, 1, 2, 4, 5])
        code, saved = self.request("/api/0/configure", self.config)
        self.assertEqual(code, 201)
        rid = saved["run_id"]
        self.assertEqual(rc.status(self.root, rid)["manifest"]["expected_active_layer_mask"], 55)
        detail = self.request("/api/0/runs/" + rid)[1]
        self.assertEqual(detail["actions"], dict(start=True, stop=False, verify=False))
        self.assertEqual(detail["state"]["manifest"]["config"], self.config)
        self.assertIsNone(detail["progress"]["accepted"])
        self.assertEqual(self.request("/api/0/runs/" + rid + "/verify", {})[0], 409)

    def test_pixel_mask_options(self):
        path = self.root / "hot.json"
        path.write_text('[{"layer":0,"tile":1,"column":2,"row":3}]')
        self.config["pixel_mask_file"] = str(path)
        self.assertEqual(self.request("/api/0/configure", self.config)[0], 409)
        self.api.pixel_masks = [str(path)]
        self.assertEqual(self.request("/api/options")[1]["pixel_masks"], [str(path)])
        self.assertEqual(self.request("/api/0/configure", self.config)[0], 201)

    def test_cli_to_web(self):
        path = self.root / "config.json"
        rc._save(path, self.config)
        result = rc.configure(path)
        self.assertEqual(self.request("/api/0/runs")[1][0]["run_id"], result["run_id"])

    def test_validation_modes_are_read_only(self):
        for group, option in (("alignment", {"online": True}), ("alignment", {"fit_only": True}),
                              ("alignment", {"mode": "yz"}), ("alignment", {"max_set_seconds": 1}),
                              ("unfolder", {"event_identification": "track"}),
                              ("tracking", {"recovery": "seeds"}), ("tracking", {"recovery": "backward"})):
            with self.subTest(option=option):
                config = deepcopy(self.config)
                config[group].update(option)
                self.assertEqual(self.request("/api/0/configure", config)[0], 409)
                state = dict(state="configured", manifest=dict(config=config))
                with patch.object(rc, "status", return_value=state), patch.object(web.subprocess, "run") as proc:
                    code, detail = self.request(self.path)
                    self.assertEqual(code, 200)
                    self.assertFalse(detail["actions"]["start"])
                    self.assertEqual(self.request(self.path + "/start", {})[0], 409)
                    proc.assert_not_called()
        self.assertFalse(list(self.root.iterdir()))

    def test_tracking_recovery(self):
        self.assertEqual(self.request("/api/0/configure", {**self.config, "wire_segment_tfs": 1024})[0], 409)
        self.config["tracking"]["recovery"] = "1"
        code, result = self.request("/api/0/configure", self.config)
        self.assertEqual(code, 201)
        run = self.request("/api/0/runs/" + result["run_id"])[1]
        self.assertTrue(run["actions"]["start"])
        self.assertEqual(run["state"]["manifest"]["config"]["tracking"]["recovery"], "1")

    def test_parallel_configure(self):
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.request("/api/0/configure", self.config)[0], range(2)))
        self.assertEqual(sorted(results), [201,409])
        self.assertEqual(len(list(self.root.glob("run-*"))), 1)

    def test_scope(self):
        for key in ("output_directory", "geometry"):
            bad = deepcopy(self.config)
            if key == "geometry":
                bad[key]["config"] = str(self.root / "unapproved.json")
            else:
                bad[key] = str(self.root / "other")
            self.assertEqual(self.request("/api/0/configure", bad)[0], 409)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_cross_origin(self):
        for headers in ({"Host":"untrusted.test"}, {"Origin":"https://other.test"},
                        {"Sec-Fetch-Site":"cross-site"}, {"X-Mosaix":""}, {"Content-Type":"text/plain"}):
            self.assertEqual(self.request("/api/0/configure", self.config, **headers)[0], 403)
        self.assertFalse(list(self.root.iterdir()))

    def test_no_general_command_or_file_access(self):
        with patch.object(web.subprocess, "run") as proc:
            for path in ("/../mosaix_run_control.py","/api/0/runs/../start",self.path+"/delete",
                         self.path+"/start?cmd=x","/api/1/configure"):
                self.assertEqual(self.request(path, {})[0], 404)
            self.assertEqual(self.request(self.path+"/start", {"args":["bad"]})[0],409)
            proc.assert_not_called()

    def test_confirm_and_duplicate_stop(self):
        self.run.mkdir()
        (self.run/"admission.lock").touch()
        state = dict(state="running",identity_verified=True,receiver={"pid":20})
        with patch.object(rc,"status",return_value=state):
            self.assertEqual(self.request(self.path+"/stop", {"confirm":"another"})[0],409)
            self.assertFalse((self.run/"stop.json").exists())
            with ThreadPoolExecutor(2) as pool:
                results = list(pool.map(lambda _:self.request(self.path+"/stop", {"confirm":self.rid}), range(2)))
            self.assertEqual(sorted(r[1]["duplicate"] for r in results), [False,True])
            self.assertEqual(self.request(self.path)[1]["display"], "stopping")
            self.assertFalse(self.request(self.path)[1]["actions"]["stop"])

    def test_display_mapping(self):
        self.run.mkdir()
        for phase, display in (("stop_requested","stopping"), ("draining","draining"),
                               ("finalizing","draining"), ("drain_timeout","draining")):
            self.assertEqual(web.presentation(dict(state="running",phase=phase), self.run), display)
        for status in ("starting","verifying","completed","failed","incomplete"):
            self.assertEqual(web.presentation(dict(state=status, phase="draining"), self.run), status)
        (self.run/"boundary.json").touch()
        self.assertEqual(web.presentation(dict(state="running"), self.run), "draining")

    def test_missing_state(self):
        self.run.mkdir()
        _, detail = self.request(self.path)
        self.assertEqual(detail["display"],"incomplete")
        self.assertFalse(any(detail["actions"].values()))
        self.assertEqual(detail["verification"],{})

    def test_journal_incremental_and_restart(self):
        self.run.mkdir()
        log = self.run/"transport.log"
        log.write_text("queued 7 0 0\naccepted 7 0 0\nemit")
        state = dict(receiver=dict(pid=20))
        self.assertEqual(self.api.progress.read(self.run,state)["queue"],1)
        with log.open("a") as stream:
            stream.write("ted 7 0 0\nfinished 7 0 0\n")
        live = self.api.progress.read(self.run,state)
        self.assertEqual((live["accepted"],live["finished"],live["queue"]),(1,1,0))
        self.assertEqual(web.Progress().read(self.run,state),live)

    def test_zero_counts(self):
        self.run.mkdir()
        for file, key in (("input_end","emitted"), ("drained","finished"), ("boundary","accepted")):
            rc._save(self.run/(file+".json"), {"pid":20,key:0})
        p = self.api.progress.read(self.run,dict(receiver=dict(pid=20)))
        self.assertTrue(p["drained"])
        self.assertEqual([p[k] for k in ("accepted","finished","queue")],[0,0,0])
        with self.assertRaises(ValueError):
            self.api.progress.read(self.run,dict(receiver=dict(pid=21)))

    def test_verify_busy(self):
        self.api.verifying.add(self.run)
        self.assertEqual(self.request(self.path+"/verify", {})[0],409)

    def test_static(self):
        html = self.request("/")[1]
        self.assertIn('<dialog id="confirm">',html)
        self.assertIn('id="dashboard"',html)
        self.assertNotIn("innerHTML",self.request("/app.js")[1])
        self.assertIn("@media",self.request("/styles.css")[1])

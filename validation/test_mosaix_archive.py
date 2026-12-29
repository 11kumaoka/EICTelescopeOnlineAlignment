"""Closed runs remain available without a running receiver or a loopback socket."""
import base64
import contextlib
import hashlib
import io
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from validation.replay_mosaix_run93 import build_step, finish_replay
from visualization.mosaix import archive, server


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run = Path(tmp.name) / "run-93-test"
        self.directory = self.run / "snapshots"
        self.directory.mkdir(parents=True)
        self.state = self.run / "state.json"
        self.state.write_text(json.dumps(dict(run_id=self.run.name, state="failed", ended_at="now")))
        self.meta = dict(file="snapshot_000320.root", run_id=self.run.name,
                         snapshot_id=320, timeframes=45151, monitoring_mask=dict(live=True))
        self.index = self.directory / "latest.json"
        self.index.write_text(json.dumps(self.meta, indent=2))
        self.root = self.directory / self.meta["file"]
        self.root.write_bytes(b"root\x00\xff")

    def test_terminal_header_and_read_only(self):
        handler = server.Handler.__new__(server.Handler)
        handler.directory = self.directory
        handler.server = Mock(server_port=1234)
        handler.path = "/latest.json"
        handler.headers = {"Host": "127.0.0.1:1234"}
        handler.send_response = handler.send_header = handler.end_headers = Mock()
        handler.wfile = io.BytesIO()
        handler.serve(True)
        handler.send_header.assert_any_call("X-Mosaix-Run-State", "failed")
        self.assertEqual(handler.wfile.getvalue(), self.index.read_bytes())
        self.assertEqual(server.queue_mask(self.directory, {}), 409)
        self.assertFalse((self.directory / "monitoring_pixel_mask.json").exists())

    def test_live_set_mode_does_not_depend_on_available_set_results(self):
        root = self.run.parent / "runs" / "run-93-new"
        handler = server.Handler.__new__(server.Handler)
        handler.directory = root / "snapshots"
        handler.directory.mkdir(parents=True)
        handler.runs = [root]
        handler.planes = handler.bounds = None
        handler.server = Mock(server_port=1234)
        handler.path = "/planes.js"
        handler.headers = {"Host": "127.0.0.1:1234"}
        handler.send_response = handler.send_header = handler.end_headers = Mock()

        def script():
            handler.wfile = io.BytesIO()
            handler.serve(True)
            return handler.wfile.getvalue().decode()

        workflow = self.run.parent / "workflow.json"
        workflow.write_text('{"sets":null}')
        self.assertIn("mosaixSetMode = false", script())
        workflow.write_text('{"sets":{"tracks":100},"private":"secret"}')
        self.assertIn("mosaixSetMode = true", script())
        self.assertNotIn("secret", script())
        workflow.unlink()
        (root / "set_alignment").mkdir()
        (root / "set_alignment/progress.json").write_text("{")
        self.assertIn("mosaixSetMode = true", script())

    def test_reject_foreign_index_and_link(self):
        self.index.write_text(json.dumps(dict(self.meta, run_id="another")))
        with self.assertRaises(ValueError):
            archive.collect(self.run)
        self.index.write_text(json.dumps(self.meta))
        self.root.unlink()
        self.root.symlink_to(self.state)
        with self.assertRaises(ValueError):
            archive.collect(self.run)
        self.state.write_text(json.dumps(dict(run_id="other", state="failed", ended_at="now")))
        self.assertIsNone(server.terminal_state(self.run))
        with self.assertRaises(ValueError):
            archive.page(self.run)

    def test_export_survives_one_unavailable_feed(self):
        bundle = self.run / "jsroot.js"
        bundle.write_bytes(b"/* pinned bundle */")
        (self.run / "LICENSE").write_text("License")
        def fake_feed(route, *args):
            if route in ("/events.json", "/set_alignment.json"):
                raise ValueError("bad data")
            return {"message": "</script>untrusted"}
        with patch.object(server, "BUNDLE", bundle), patch.object(server, "SHA256", hashlib.sha256(
                bundle.read_bytes()).hexdigest()), patch.object(server, "feed", fake_feed), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertIn("window.mosaixSetMode = false", archive.page(self.run))
            (self.run / "set_alignment").mkdir()
            page = archive.page(self.run)
        self.assertIn("window.mosaixSetMode = true", page)
        self.assertIn("Replay failed · Partial results", page)
        self.assertNotIn("untrusted", page)
        self.assertNotIn("<script defer src=", page)
        self.assertLess(page.index('<div id="plots"'), page.index('window.mosaixArchive = true'))
        data = json.loads(re.search('id="archive-data">(.*?)</script>', page)[1])
        self.assertNotIn("/events.json", data)
        self.assertNotIn("/set_alignment.json", data)
        self.assertIn("/fits.json", data)
        self.assertEqual(base64.b64decode(data["/latest.json"]), self.index.read_bytes())
        self.assertEqual(base64.b64decode(data["/" + self.root.name]), self.root.read_bytes())

    def test_build_log_preserves_first_compiler_error(self):
        directory = self.run.parent
        log = directory / "build.log"
        console = io.StringIO()
        first = "MosaixMille.cc:220: error: missing template keyword"
        with contextlib.redirect_stdout(console):
            build_step(directory, [sys.executable, "-c", "print('configured')"])
            with self.assertRaises(RuntimeError) as caught:
                build_step(directory, [sys.executable, "-u", "-c",
                    f"import sys; print({first!r},file=sys.stderr); print('gmake: Error 2'); sys.exit(2)"])
        self.assertIn(first, str(caught.exception))
        self.assertIn("status 2", str(caught.exception))
        self.assertIn(str(log), str(caught.exception))
        for output in (console.getvalue(), log.read_text()):
            self.assertIn("configured", output)
            self.assertLess(output.index(first), output.index("gmake: Error 2"))
        with self.assertRaisesRegex(RuntimeError, "build.log"):
            finish_replay(directory, None, None, 2)

    def test_error_stays_failure_even_after_monitor_closes(self):
        for interactive in (True, False):
            process = Mock()
            process.poll.return_value = None
            process.wait.side_effect = KeyboardInterrupt()
            with patch("sys.stdin.isatty", return_value=interactive), \
                    patch.object(archive, "export") as export, contextlib.redirect_stderr(io.StringIO()), \
                    contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(RuntimeError, "Run failed"):
                finish_replay(self.run.parent, self.run, process, 1)
            export.assert_called_once_with(self.run, (self.run.parent / "monitor.html").resolve())
            self.assertEqual(process.wait.called, interactive)

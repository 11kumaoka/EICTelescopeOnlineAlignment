"""Local web adapter for the MOSAIX Run Control API. No in-memory run ownership."""
import argparse
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
from urllib.parse import urlsplit

from calibration import mosaix_run_control as rc

WEB = Path(__file__).with_name("mosaix_web")
DEFAULT = rc._read(Path(__file__).with_name("config") / "mosaix_run_example.json")
ASSETS = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
          "/styles.css": ("styles.css", "text/css")}
TERMINAL = {"completed", "failed"}


def optional(path):
    return rc._read(path) if os.path.lexists(path) else {}


def web_run(config):
    """Only fixed-geometry acquisition is started here. CLI studies remain inspectable."""
    alignment, unfolder, tracking = config["alignment"], config["unfolder"], config["tracking"]
    return ("wire_segment_tfs" not in config  # The Web receiver has no Coordinator to free these files.
            and all(isinstance(obj, dict) for obj in (alignment, unfolder, tracking))
            and not alignment.get("online") and not alignment.get("fit_only")
            and not {"mode", "fixed_layers", "max_set_seconds"}.intersection(alignment)
            and unfolder.get("event_identification", "time") == "time"
            and tracking.get("recovery", "0") in ("0", "1"))


def presentation(state, run):
    """Keep CLI state intact. Only subdivide the active receiver phase."""
    if state["state"] != "running":
        return state["state"]
    if (run / "boundary.json").exists() or state.get("phase") in ("draining", "finalizing", "drain_timeout"):
        return "draining"
    if (run / "stop.json").exists() or state.get("phase") == "stop_requested":
        return "stopping"
    return "running"


class Progress:
    """Incrementally count complete, flushed journal lines. Never infer a verified result."""
    def __init__(self):
        self.lock = threading.Lock()
        self.cursors = {}

    def read(self, run, state):
        boundary = optional(run / "boundary.json")
        drained = optional(run / "drained.json")
        end = optional(run / "input_end.json")
        pid = state.get("receiver", {}).get("pid")
        for row in (boundary, drained, end):
            if row and (not pid or row.get("pid") != pid or row.get("run_id", run.name) != run.name):
                raise ValueError("Progress owner mismatch")
        accepted = boundary.get("accepted")
        finished = drained.get("finished")
        queue = 0 if end else None
        path = run / "transport.log"
        if not end or not drained:
            with self.lock:
                if path.is_file() and not path.is_symlink():
                    with path.open("rb") as stream:
                        stat = os.fstat(stream.fileno())
                        inode, offset, counts = self.cursors.get(run, (None, 0, Counter()))
                        if inode != stat.st_ino or stat.st_size < offset:
                            offset, counts = 0, Counter()
                        stream.seek(offset)
                        for line in stream:
                            if not line.endswith(b"\n"):
                                break
                            stage, _, seq, tf = line.split()
                            if seq != tf:
                                raise ValueError("Inconsistent journal identity")
                            counts[stage] += 1
                            offset += len(line)
                        self.cursors[run] = stat.st_ino, offset, counts
                        if counts[b"accepted"]:
                            if accepted is None:
                                accepted = counts[b"accepted"]
                            if finished is None:
                                finished = counts[b"finished"]
                            if not end:
                                queue = counts[b"queued"] - counts[b"emitted"]
        else:
            with self.lock:
                self.cursors.pop(run, None)
        return dict(accepted=accepted, finished=finished, queue=queue, drained=bool(drained),
                    buffered=not bool(drained), reason=boundary.get("reason"))


class Controller:
    def __init__(self, outputs, geometries, dashboard, pixel_masks=()):
        self.roots = [rc._path(p) for p in outputs]
        self.geometries = geometries
        self.pixel_masks = pixel_masks
        self.dashboard = dashboard
        self.progress = Progress()
        self.verifying = set()
        self.lock = threading.Lock()

    def options(self):
        planes = {}
        for name in self.geometries:
            path = rc._path(name)
            if path.is_file():
                order = rc._read(path).get("daq_planes")
                if order is not None:
                    from geometry.mosaix.planes import plane_order
                    planes[name] = list(plane_order(order))
        return dict(defaults=DEFAULT, pixel_masks=self.pixel_masks, daq_planes=planes, outputs=list(map(str, self.roots)),
                    geometries=self.geometries, dashboard=self.dashboard)

    def history(self, root):
        rows = []
        if root.exists():
            for run in root.glob("run-*"):
                if not rc.RUN_ID.fullmatch(run.name) or not run.is_dir() or run.is_symlink():
                    continue
                try:
                    state = rc.status(root, run.name)
                    rows.append(dict(run_id=run.name, number=state["run_number"],
                                     status=presentation(state, run), at=state.get("configured_at", "")))
                except (ValueError, KeyError, TypeError, OSError) as exc:
                    rows.append(dict(run_id=run.name, number=run.name.split("-")[1],
                                     status="incomplete", error=str(exc), at=""))
        return sorted(rows, key=lambda r: r["at"], reverse=True)

    def detail(self, root, rid):
        state = rc.status(root, rid)
        run = root / rid
        display = presentation(state, run)
        final = state["state"] in TERMINAL
        report = optional(run / "verification.json") if final else {}
        if report and report.get("run_id") != rid:
            raise ValueError("Verification owner mismatch")
        checks = []
        folder = root / "rechecks"
        if final and not folder.is_symlink():
            for path in folder.glob(rid + "-*.json"):
                check = rc._read(path)
                if check["run_id"] != rid:
                    raise ValueError("Recheck owner mismatch")
                checks.append(check)
        checks.sort(key=lambda c: c["verified_at"], reverse=True)
        with self.lock:
            busy = run in self.verifying
        progress = self.progress.read(run, state)
        if report.get("accepted_tf_complete") is True:
            progress.update(accepted=report["tf_audit"]["accepted"], finished=report["tf_audit"]["completed"],
                            queue=0, buffered=False)
        online = optional(run / "online_alignment.json")
        if online and online["run_id"] != rid:
            raise ValueError("Online alignment owner mismatch")
        return dict(state=state, display=display, directory=str(run), progress=progress, online=online or None,
                    verification=report, rechecks=checks, rechecking=busy,
                    actions=dict(start=display == "configured" and web_run(state["manifest"]["config"]),
                                 stop=display == "running" and state.get("identity_verified") is True,
                                 verify=final and not busy))

    def configure(self, root, body):
        if not web_run(body):
            raise ValueError("Web runs require fixed geometry, time clustering, recovery 0 or 1 and no MXTF journal")
        if "pixel_mask_file" in body and body["pixel_mask_file"] not in self.pixel_masks:
            raise ValueError("Choose a server-approved pixel mask")
        if (body["output_directory"] != str(root) or body["geometry"]["config"] not in self.geometries):
            raise ValueError("Choose a server-approved output and geometry")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            rc._save(path, body)
            return rc.configure(path)

    def execute(self, root, rid, action, body):
        if not rc.RUN_ID.fullmatch(rid) or (root / rid).is_symlink():
            raise ValueError("Invalid Run ID")
        if action == "stop":
            rc._fields(body, "confirm")
            if body["confirm"] != rid:
                raise ValueError("Confirm the selected Run ID")
            return rc.stop(root, rid)
        rc._fields(body, "")
        if action == "start":
            if not web_run(rc.status(root, rid)["manifest"]["config"]):
                raise ValueError("Use the original CLI to start this run")
            # Run the CLI's existing start(detach=True) in a single-threaded interpreter.
            # Never fork the threaded HTTP server into a Python supervisor.
            child = subprocess.run([sys.executable, "-B", "-m", "calibration.mosaix_run_control",
                                    "start", str(root), rid, "--detach"], cwd=rc.REPO,
                                   stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                   start_new_session=True)
            if child.returncode:
                raise ValueError(child.stderr.strip()[-500:] or "Start failed")
            return json.loads(child.stdout)
        if action != "verify":
            raise ValueError("Unknown operation")
        run = root / rid
        with self.lock:
            if run in self.verifying:
                raise ValueError("Verify already in progress")
            self.verifying.add(run)
        try:
            return rc.verify(root, rid)
        finally:
            with self.lock:
                self.verifying.remove(run)


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, data, mime="application/json"):
        if not isinstance(data, bytes):
            data = json.dumps(data, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def dispatch(self):
        host = self.headers.get("Host")
        port = self.server.server_port
        origin = self.headers.get("Origin")
        if (host not in (f"localhost:{port}", f"127.0.0.1:{port}")
                or origin and origin != f"http://{host}"
                or self.headers.get("Sec-Fetch-Site") == "cross-site"):
            return self.reply(403, dict(error="Local same-origin access only"))
        api = self.server.api
        post = self.command == "POST"
        if not post and self.path in ASSETS:
            file, mime = ASSETS[self.path]
            return self.reply(200, (WEB / file).read_bytes(), mime)
        if not post and self.path == "/api/options":
            return self.reply(200, api.options())
        route = re.fullmatch(r"/api/([0-9]{1,4})/(runs|configure)(?:/([a-z0-9-]+)(?:/(start|stop|verify))?)?", self.path)
        if not route or int(route[1]) >= len(api.roots):
            return self.reply(404, dict(error="Unknown resource"))
        root = api.roots[int(route[1])]
        resource, rid, action = route.groups()[1:]
        if not post and resource == "runs" and not action:
            return self.reply(200, api.detail(root, rid) if rid else api.history(root))
        if not post or not ((resource == "configure" and not rid) or (resource == "runs" and action)):
            return self.reply(405, dict(error="Unsupported operation"))
        if (self.headers.get_content_type() != "application/json" or self.headers.get("X-Mosaix") != "1"
                or self.headers.get("Transfer-Encoding")):
            return self.reply(403, dict(error="Expected MOSAIX JSON request"))
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length <= 65536:
            return self.reply(413, dict(error="Invalid request size"))
        data = json.loads(self.rfile.read(length), object_pairs_hook=rc._unique)
        if not isinstance(data, dict):
            raise ValueError("Expected object")
        if resource == "configure":
            return self.reply(201, api.configure(root, data))
        result = api.execute(root, rid, action, data)
        return self.reply(202 if action in ("start", "stop") else 200, result)

    def do_GET(self):
        try:
            self.dispatch()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError) as exc:
            self.reply(409, dict(error=str(exc)))

    do_POST = do_GET


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", action="append")
    parser.add_argument("--geometry", action="append")
    parser.add_argument("--pixel-mask", action="append", default=[], help="Allowed pixel mask JSON (repeatable)")
    parser.add_argument("--dashboard", default="http://127.0.0.1:8080/")
    parser.add_argument("--port", type=int, default=8091)
    parser.add_argument("--docker-published", action="store_true", help="Only with Docker -p 127.0.0.1:PORT:PORT")
    args = parser.parse_args()
    if urlsplit(args.dashboard).scheme not in ("http", "https"):
        parser.error("Expected an HTTP dashboard URL")
    host = "0.0.0.0" if args.docker_published else "127.0.0.1"
    with ThreadingHTTPServer((host, args.port), Handler) as server:
        server.api = Controller(args.output or [DEFAULT["output_directory"]],
                                args.geometry or [DEFAULT["geometry"]["config"]], args.dashboard, args.pixel_mask)
        print(f"http://127.0.0.1:{server.server_port}/", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()

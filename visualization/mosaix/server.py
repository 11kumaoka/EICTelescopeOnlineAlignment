"""Serve only the MOSAIX dashboard and monitoring data on IPv4 loopback."""

import argparse
from functools import lru_cache, partial
import gzip
import hashlib
import json
from itertools import product
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import threading

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from geometry.mosaix import Geometry, LAYERS, TILES, load_config
from geometry.mosaix.planes import plane_order
from visualization.mosaix.subtf_monitor import WindowMonitor
from visualization.mosaix.map_deltas import delta_response
from visualization.mosaix.intervals import REFRESH_DEFAULTS, refresh_interval
from visualization.mosaix.set_monitor import SCHEMA as SET_SCHEMA, backlog_monitor, set_monitor
from visualization.mosaix.fit_monitor import monitor
from visualization.mosaix.geometry_monitor import geometry_monitor
from visualization.mosaix.statistics_monitor import statistics_monitor
from visualization.mosaix.event_monitor import event_monitor, event_feed
from visualization.mosaix.tracking_monitor import tracking_monitor

HERE = Path(__file__).resolve().parent
BUNDLE = HERE.parents[1] / "external/jsroot-7.10.1/jsroot.js"
SHA256 = "9b249e68171cea7018377f195670ddf559aeb45144e1df190e7059d5e167dda8"
ASSETS = {
    "/live_maps.js": (HERE / "live_maps.js", "text/javascript"),
    "/canvas_maps.js": (HERE / "canvas_maps.js", "text/javascript"),
    "/series.js": (HERE / "series.js", "text/javascript"),
    "/tracking.js": (HERE / "tracking.js", "text/javascript"),
    "/events.js": (HERE / "events.js", "text/javascript"),
    "/events.css": (HERE / "events.css", "text/css"),
    "/subtf.js": (HERE / "subtf.js", "text/javascript"),
    "/subtf.css": (HERE / "subtf.css", "text/css"),
    "/": (HERE / "index.html", "text/html; charset=utf-8"),
    "/dashboard.css": (HERE / "dashboard.css", "text/css"),
    "/statistics.js": (HERE / "statistics.js", "text/javascript"),
    "/geometry.js": (HERE / "geometry.js", "text/javascript"),
    "/set_alignment.js": (HERE / "set_alignment.js", "text/javascript"),
    "/set_alignment.css": (HERE / "set_alignment.css", "text/css"),
    "/fits.js": (HERE / "fits.js", "text/javascript"),
    "/alignment.js": (HERE / "alignment.js", "text/javascript"),
    "/correlations.js": (HERE / "correlations.js", "text/javascript"),
    "/dashboard.js": (HERE / "dashboard.js", "text/javascript"),
    "/jsroot-7.10.1.js": (BUNDLE, "text/javascript"),
}


def sensor_bounds(root):
    """Project the active tile corners onto Monitoring X and Y in mm."""
    path = root / "geometry.json"
    try:
        geometry = Geometry(load_config(path)) if path.is_file() and not path.is_symlink() else Geometry()
    except ValueError as error:
        # Archived runs may only have a mapping or use an older geometry schema.
        print(f"Using development sensor bounds for {path}: {error}", file=sys.stderr)
        geometry = Geometry()
    width, height, _ = geometry.tile_size_mm
    bounds = []
    for layer in range(geometry.layer_count):
        tiles = [geometry.tile_pose(layer, i) for i in range(TILES)]
        corners = [tile.apply((sx * width / 2, sy * height / 2, 0))
                   for tile in tiles for sx, sy in product((-1, 1), repeat=2)]
        _, x, y = zip(*corners)
        bounds.append([[min(x), max(x)], [min(y), max(y)]])
    return bounds


def direct_mxtf(root):
    """Only this run's explicit input mode can make the builder log inapplicable."""
    path = root / "manifest.json"
    if path.is_symlink() or not path.is_file():
        return False
    try:
        data = json.loads(path.read_bytes())
        return (isinstance(data, dict) and data.get("run_id") == root.name
                and isinstance(data.get("config"), dict)
                and data["config"].get("input_mode") == "direct-mxtf")
    except (OSError, ValueError):
        return False


def direct_window_status(run_id):
    return {"run_id": run_id, "input_mode": "direct-mxtf", "available": False}


def run_planes(root):
    """Read only the mapping, never expose a run configuration over HTTP."""
    orders = set()
    sources = [root/'geometry.json']
    if not direct_mxtf(root):
        sources.append(root/'builder/daq_planes.json')
    for path in sources:
        if path.is_file() and not path.is_symlink():
            order = json.loads(path.read_text()).get('daq_planes')
            if order is not None:
                orders.add(plane_order(order))
    if len(orders) > 1:
        raise ValueError("Geometry and builder DAQ mappings disagree")
    return next(iter(orders), None)


MASK_LOCK = threading.Lock()
FEEDS = ("/events.json", "/tracking.json", "/subtf.json", "/fits.json", "/geometry.json",
         "/statistics.json", "/set_alignment.json")


def terminal_state(root):
    """Only expose the terminal state for this run, never the process metadata."""
    path = root / "state.json"
    try:
        if path.is_file() and not path.is_symlink():
            data = json.loads(path.read_bytes())
            if (isinstance(data, dict) and data.get("run_id") == root.name and data.get("ended_at")
                    and data.get("state") in ("failed", "completed", "stopped")):
                if data["state"] == "completed" and data.get("termination_reason") == "operator_stop":
                    return "stopped"
                return data["state"]
    except (OSError, ValueError):
        pass
    return None


def feed(route, directory, runs, windows):
    if route == "/tracking.json":
        return tracking_monitor(directory.parent)
    if route == "/events.json":
        return event_monitor(directory.parent)
    if route == "/subtf.json":
        if direct_mxtf(directory.parent):
            return direct_window_status(directory.parent.name)
        return windows.snapshot() if windows else None
    if route == "/statistics.json":
        return statistics_monitor([directory, *(p / "snapshots" for p in runs)])
    if route == "/set_alignment.json":
        return set_monitor([directory.parent, *runs])
    if route == "/fits.json":
        return monitor(runs)
    if route == "/geometry.json":
        return geometry_monitor(runs)
    raise ValueError("Unknown monitoring feed")


def uses_track_sets(root):
    """Identify a set replay even before progress.json exists or when it cannot be read."""
    if (root / "set_alignment").exists():
        return True
    # Run 93 writes the workflow before it starts acquisition and the set worker.
    workflow = root.parent.parent / "workflow.json"
    if root.parent.name == "runs" and workflow.is_file() and not workflow.is_symlink():
        try:
            data = json.loads(workflow.read_bytes())
            return isinstance(data, dict) and isinstance(data.get("sets"), dict)
        except (OSError, ValueError):
            # Do not present acquisition residuals as final while the mode is unknown.
            return True
    return False


def planes_script(planes, bounds, set_mode=False, intervals=None, *, direct=False):
    return (f"const daqPlanes = {json.dumps(planes)};\n"
            f"const sensorBounds = {json.dumps(bounds)};\n"
            f"window.mosaixSetMode = {json.dumps(set_mode)};\n"
            f"window.mosaixDirectMxtf = {json.dumps(direct)};\n"
            f"window.mosaixIntervals = {json.dumps({**REFRESH_DEFAULTS, **(intervals or {})})};")


def validate_mask(command, layer_count=LAYERS):
    if not isinstance(command, dict) or set(command) != {"session", "revision", "pixels"}:
        raise ValueError
    if type(command["revision"]) is not int or not isinstance(command["session"], str):
        raise ValueError
    pixels = command["pixels"]
    if not isinstance(pixels, list) or len(pixels) > 2048:
        raise ValueError
    limits = dict(layer=layer_count, tile=12, column=156, row=444)
    seen = set()
    for pixel in pixels:
        if not isinstance(pixel, dict) or pixel.keys() != limits.keys():
            raise ValueError
        if any(type(pixel[k]) is not int or not 0 <= pixel[k] < n for k, n in limits.items()):
            raise ValueError
        seen.add(tuple(pixel[k] for k in limits))
    if len(seen) != len(pixels):
        raise ValueError


def queue_mask(directory, command):
    # Use a fixed filename. Never follow a file supplied by the browser.
    with MASK_LOCK:
        index = directory / "latest.json"
        target = directory / "monitoring_pixel_mask.json"
        if index.is_symlink() or target.is_symlink() or directory.is_symlink():
            return 403
        if terminal_state(directory.parent):
            return 409
        current = json.loads(index.read_bytes()).get("monitoring_mask")
        if not current or not current["live"] or command["session"] != current["session"] or (
                command["revision"] != current["revision"] + 1):
            return 409
        if target.exists():
            pending = json.loads(target.read_bytes())
            if pending.get("session") == current["session"] and pending["revision"] > current["revision"]:
                return 409
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as tmp:
            name = Path(tmp.name)
            try:
                tmp.write(json.dumps(command).encode())
                tmp.close()
                os.replace(name, target)
            finally:
                name.unlink(missing_ok=True)
        return 202


def progress_stamps(roots):
    stamps = []
    for root in roots:
        path = root / "set_alignment" / "progress.json"
        if path.parent.is_symlink() or path.is_symlink():
            raise ValueError("Unexpected link")
        try:
            info = path.stat()
        except FileNotFoundError:
            stamps.append(None)
        else:
            stamps.append((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
    return tuple(stamps)


def alignment_state(root, doc):
    """Run Control finishes before the independent track-set worker."""
    if (not isinstance(doc, dict) or doc.get("schema") != SET_SCHEMA or doc.get("run_id") != root.name
            or not isinstance(doc.get("sets"), list)):
        return "alignment-unavailable"
    return {"FAILED": "alignment-failed", "RUNNING": "aligning",
            "COMPLETED": "completed"}.get(doc.get("state"), "alignment-unavailable")


@lru_cache(maxsize=2)
def _set_state(root, stamp):
    # Do not parse a large progress journal on every /latest.json heartbeat.
    return alignment_state(root, json.loads((root/"set_alignment/progress.json").read_bytes()))


def monitor_state(root):
    state = terminal_state(root)
    if state != "completed" or not uses_track_sets(root):
        return state
    try:
        return _set_state(root, progress_stamps((root,)))
    except (OSError, ValueError, TypeError):
        return "alignment-unavailable"


def encode_feed(data):
    payload = json.dumps(data, allow_nan=False, separators=(",", ":")).encode()
    return payload, '"' + hashlib.blake2s(payload, digest_size=16).hexdigest() + '"'


class _ProgressChanged(ValueError):
    pass


@lru_cache(maxsize=2)
def compact_sets(roots, stamps):
    # The writer atomically replaces progress.json. Never cache a mixed generation.
    result = encode_feed(dict(set_monitor(roots, compact=True), live_backlog=True))
    if progress_stamps(roots) != stamps:
        raise _ProgressChanged("Set progress changed while reading")
    return result


def live_feed(path, directory, runs, windows):
    route, _, query = path.partition("?")
    if route == "/fits.json" and query == "selection=1":
        # In set mode the actual fits come from the set worker. Avoid reading
        # the acquisition tracks journal twice just to show selection totals.
        return encode_feed(monitor(runs, include_chi2=False))
    if route == "/tracking.json" and query == "incremental=1":
        # Don't let a late first visit monopolize the request thread for the full journal.
        return encode_feed(tracking_monitor(directory.parent, byte_budget=64 * 1024 * 1024))
    if route == "/events.json" and query:
        return encode_feed(event_feed(directory.parent, query))
    if route == "/set_alignment.json" and query == "backlog=1":
        return encode_feed(backlog_monitor([directory.parent, *runs]))
    if route == "/set_alignment.json" and query == "compact=1":
        roots = tuple(dict.fromkeys([directory.parent, *runs]))
        try:
            return compact_sets(roots, progress_stamps(roots))
        except _ProgressChanged:
            return compact_sets(roots, progress_stamps(roots))
    return encode_feed(feed(route, directory, runs, windows))


class Handler(BaseHTTPRequestHandler):
    def __init__(self, *args, directory, runs=(), windows=None, planes=None, bounds=None, intervals=None, **kwargs):
        self.intervals = intervals
        self.bounds = bounds
        self.planes = planes
        self.windows = windows
        self.runs = runs
        self.directory = directory
        super().__init__(*args, **kwargs)

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; "
                         "frame-ancestors 'none'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_POST(self):
        if self.path != "/monitoring-mask":
            return self.send_error(404)
        port = self.server.server_port
        suffix = "" if port == 80 else f":{port}"
        host = self.headers.get("Host")
        if host not in ("localhost" + suffix, "127.0.0.1" + suffix) or (
                self.headers.get("Origin") != "http://" + host):
            return self.send_error(403)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if self.headers.get_content_type() != "application/json" or not 0 < size <= 262144:
                return self.send_error(400)
            command = json.loads(self.rfile.read(size))
            validate_mask(command, len(self.bounds) if self.bounds else LAYERS)
        except (ValueError, RecursionError):
            return self.send_error(400)
        try:
            status = queue_mask(self.directory, command)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return self.send_error(503)
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        self.serve(True)

    def do_HEAD(self):
        self.serve(False)

    def serve(self, body):
        port = self.server.server_port
        suffix = "" if port == 80 else f":{port}"
        if self.headers.get("Host") not in ("localhost" + suffix, "127.0.0.1" + suffix):
            return self.send_error(403)
        route = self.path.partition("?")[0]
        if route == "/planes.js":
            set_mode = any(uses_track_sets(run) for run in (self.directory.parent, *self.runs))
            payload = planes_script(self.planes, self.bounds, set_mode, getattr(self, 'intervals', None),
                                    direct=direct_mxtf(self.directory.parent)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            if body:
                self.wfile.write(payload)
            return
        if route == "/map-delta":
            try:
                data = delta_response(self.directory, self.path)
            except FileNotFoundError:
                return self.send_error(404)
            except (OSError, ValueError, TypeError, OverflowError):
                return self.send_error(503, "Map updates unavailable")
            compress = "gzip" in self.headers.get("Accept-Encoding", "") and len(data) > 1024
            if compress:
                data = gzip.compress(data, compresslevel=1)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            if compress:
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if body:
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass
            return
        if route in FEEDS:
            try:
                payload, etag = live_feed(self.path, self.directory, self.runs, self.windows)
            except (OSError, ValueError, KeyError, TypeError, IndexError, OverflowError):
                return self.send_error(503, "Monitoring metadata unavailable or inconsistent")
            if self.headers.get("If-None-Match") == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("ETag", etag)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            if body:
                self.wfile.write(payload)
            return
        if route in ASSETS:
            path, mime = ASSETS[route]
        elif route == "/latest.json" or re.fullmatch(r"/(?:snapshot|live)_[0-9]{6,20}\.root", route):
            path = self.directory / route[1:]
            mime = "application/json" if route == "/latest.json" else "application/octet-stream"
        else:
            return self.send_error(404)
        state = monitor_state(self.directory.parent) if route == "/latest.json" else None
        try:
            # Open once, so retention or an atomic index replacement cannot change the response.
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            if route in ASSETS:
                fd = os.open(path, flags)
            else:
                directory = os.open(self.directory, flags | os.O_DIRECTORY)
                try:
                    if self.path == "/latest.json?live=1" and state is None:
                        try:
                            fd = os.open("live.json", flags, dir_fd=directory)
                        except FileNotFoundError:
                            fd = os.open("latest.json", flags, dir_fd=directory)
                    else:
                        fd = os.open(path.name, flags, dir_fd=directory)
                finally:
                    os.close(directory)
        except FileNotFoundError:
            return self.send_error(404)
        except OSError:
            return self.send_error(403)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            os.close(fd)
            return self.send_error(404)
        with os.fdopen(fd, "rb") as source:
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(info.st_size))
            if state:
                self.send_header("X-Mosaix-Run-State", state)
            self.end_headers()
            if body:
                try:
                    shutil.copyfileobj(source, self.wfile)
                except (BrokenPipeError, ConnectionResetError):
                    pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshots", type=Path, required=True)
    parser.add_argument("--alignment-run", type=Path, action="append", default=[],
                        help="Run directory containing mille and mailbox or jobs (repeatable)")
    parser.add_argument("--window-log", type=Path, help="Matching TF Builder subtf-windows.jsonl")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--refresh", action="append", type=refresh_interval, default=[], metavar="VIEW=SECONDS",
                        help="Auto refresh per view, repeatable. Views: " + ", ".join(REFRESH_DEFAULTS))
    args = parser.parse_args()
    if not BUNDLE.is_file() or hashlib.sha256(BUNDLE.read_bytes()).hexdigest() != SHA256:
        parser.error("Run bash visualization/mosaix/prepare.sh to install the pinned JSROOT bundle")
    if not 0 <= args.port <= 65535:
        parser.error("Invalid port")
    orders = {run_planes(p) for p in [args.snapshots.resolve().parent, *args.alignment_run]}
    if len(orders) != 1:
        parser.error("Use a separate dashboard for runs with different DAQ mappings")
    planes = orders.pop()
    if args.window_log and not direct_mxtf(args.snapshots.resolve().parent):
        mapping = args.window_log.parent / 'daq_planes.json'
        if mapping.exists() and plane_order(json.loads(mapping.read_text())['daq_planes']) != planes:
            parser.error("Window log and snapshots have different DAQ mappings")
    bounds = sensor_bounds(args.snapshots.resolve().parent)
    handler = partial(Handler, planes=planes, intervals=dict(args.refresh), bounds=bounds,
                      windows=WindowMonitor(args.window_log, layer_count=len(bounds)), directory=args.snapshots.resolve(),
                      runs=[p.resolve() for p in args.alignment_run])
    with ThreadingHTTPServer(("127.0.0.1", args.port), handler) as http:
        print(f"http://127.0.0.1:{http.server_port}/", flush=True)
        try:
            http.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()

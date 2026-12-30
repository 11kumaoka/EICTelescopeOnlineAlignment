"""Export the last Run Control snapshot and dashboard feeds for read-only offline use.

python3 -B -m visualization.mosaix.archive RUN_DIRECTORY OUTPUT.html
"""
import argparse
import base64
import hashlib
import html
import json
from pathlib import Path
import re
import sys

from . import server
from .event_monitor import split_events


def collect(run):
    directory = run / "snapshots"
    latest = directory / "latest.json"
    if directory.is_symlink() or latest.is_symlink() or not latest.is_file():
        raise ValueError("Missing regular snapshot index")
    raw = latest.read_bytes()
    meta = json.loads(raw)
    name = meta["file"]
    if meta["run_id"] != run.name or not re.fullmatch(r"snapshot_[0-9]{6,20}\.root", name):
        raise ValueError("Wrong run or snapshot filename")
    if name != f"snapshot_{meta['snapshot_id']:06d}.root":
        raise ValueError("Inconsistent snapshot number")
    path = directory / name
    if path.is_symlink() or not path.is_file():
        raise ValueError("Missing regular ROOT snapshot")
    # Keep the exact JSON order for JSROOT's embedded metadata check.
    payload = {"/latest.json": raw, "/" + name: path.read_bytes()}
    if not payload["/" + name].startswith(b"root"):
        raise ValueError("Invalid ROOT file")
    windows = server.WindowMonitor(run / "builder/subtf-windows.jsonl")
    for route in server.FEEDS:
        try:
            value = server.feed(route, directory, [run], windows)
            payload[route] = json.dumps(value, allow_nan=False, separators=(",", ":")).encode()
        except (OSError, ValueError, KeyError, TypeError, IndexError, OverflowError) as error:
            # Keep other tabs usable. An absent archive feed returns HTTP 503.
            print(f"Unavailable {route}: {error}", file=sys.stderr)
    return meta, payload


# Only the public dashboard resources are embedded. No arbitrary file paths or network fallback.
READER = """
window.mosaixArchive = true;
(() => {
  const encoded = document.getElementById('archive-data');
  const data = JSON.parse(encoded.textContent);
  encoded.textContent = '';
  encoded.remove();
  window.fetch = async (path, options = {}) => {
    if ((options.method || 'GET') !== 'GET') return new Response(null, {status: 405});
    if (!Object.prototype.hasOwnProperty.call(data, path)) return new Response(null, {status: 503});
    const raw = atob(data[path]);
    const bytes = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; ++i) bytes[i] = raw.charCodeAt(i);
    return new Response(bytes, {headers: {'Content-Type':
      path.endsWith('.json') ? 'application/json' : 'application/octet-stream'}});
  };
})();
"""


def pack_events(payload):
    # Keep all event records in the standalone file. Decode older CKF details
    # individually on selection instead of parsing both complete lists up front.
    if not payload.get("/events.json"):
        return
    live = json.loads(payload["/events.json"])
    if not isinstance(live, dict) or not isinstance(live.get("events"), list):
        return
    summary, details = split_events(live, live.pop("final", None), "0" * 24)
    payload["/events.json"] = json.dumps(summary, separators=(",", ":")).encode()
    for key, event in details.items():
        payload["/events.json?detail=" + key] = json.dumps(
            dict(detail=key, event=event), separators=(",", ":")).encode()


def page(run, *, partial=False):
    run = run.resolve()
    state = server.terminal_state(run)
    if not state:
        raise ValueError("Only closed runs can be archived")
    meta, payload = collect(run)
    pack_events(payload)
    bundle = server.BUNDLE.read_bytes()
    if hashlib.sha256(bundle).hexdigest() != server.SHA256:
        raise ValueError("Install the pinned JSROOT bundle with visualization/mosaix/prepare.sh")
    license_text = server.BUNDLE.with_name("LICENSE").read_text(encoding="latin1")
    encoded = {key: base64.b64encode(value).decode("ascii") for key, value in payload.items()}
    scripts = ['<script type="application/json" id="archive-data">' + json.dumps(encoded) + '</script>',
               '<script>' + READER + '</script>']

    def script(match):
        path = match.group(1)
        if path == "/planes.js":
            code = server.planes_script(server.run_planes(run), server.sensor_bounds(run),
                                        server.uses_track_sets(run))
        elif path == "/jsroot-7.10.1.js":
            code = bundle.decode()
        else:
            code = server.ASSETS[path][0].read_text()
        if "</script" in code.lower():
            raise ValueError("Unsafe inline script")
        scripts.append("<script>\n" + code + "\n</script>")
        return ""

    template = server.ASSETS["/"][0].read_text()
    template = re.sub(r'<link rel="stylesheet" href="([^"]+)">',
                      lambda m: "<style>" + server.ASSETS[m[1]][0].read_text() + "</style>", template)
    template = re.sub(r'<script defer src="([^"]+)"></script>', script, template)
    policy = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
              "img-src data: blob:; font-src data:; base-uri 'none'; form-action 'none'")
    template = template.replace('<meta charset="utf-8">', '<meta charset="utf-8">\n'
                                f'<meta http-equiv="Content-Security-Policy" content="{policy}">')
    if state == "completed" and server.uses_track_sets(run):
        # Label this exact archived generation, even if a worker is still running.
        feed = json.loads(payload.get("/set_alignment.json", b"{}")) or {}
        runs = feed.get("runs", [])
        state = server.alignment_state(run, runs[0] if len(runs) == 1 else None)
    status = {"failed": "Replay failed · Partial results", "stopped": "Replay stopped",
              "aligning": "Acquisition completed · Alignment incomplete",
              "alignment-unavailable": "Acquisition completed · Alignment status unavailable",
              "alignment-failed": "Acquisition completed · Alignment failed · Partial results",
              "completed": "Replay completed"}[state]
    if partial and state not in ("failed", "alignment-failed"):
        status = "Capture failed · Partial results"
    message = (f"Saved snapshot #{int(meta['snapshot_id'])} · {int(meta['timeframes']):,} TF"
               f" · {status} · Read only")
    template = template.replace('id="run-state" class="monitor-warning" role="status" hidden>',
                                'id="run-state" class="monitor-warning" role="status">' + message)
    # Inline scripts run immediately, so place them after all controls, in their original order.
    scripts.append('<template id="jsroot-license">' + html.escape(license_text) + '</template>')
    return template.replace("</body>", "\n".join(scripts) + "\n</body>")


def export(run, target, *, partial=False):
    contents = page(run, partial=partial)
    with target.open("x", encoding="utf-8") as stream:
        stream.write(contents)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    export(args.run, args.output)

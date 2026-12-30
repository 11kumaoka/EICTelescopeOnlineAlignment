"""Join the acquisition journals without ever splitting a parent timeframe."""
from contextlib import ExitStack
from decimal import Decimal
import hashlib
from itertools import islice
import json
from pathlib import Path
import time


def set_windows(seconds, integration_window_ps=50_000_000):
    """Use the acquisition clock, not replay wall time, for the optional limit."""
    if (type(integration_window_ps) is not int
            or not 0 < integration_window_ps <= (2**64 - 1) // (2**32 - 1)):
        raise ValueError("Invalid MXTF integration window in ps")
    if type(seconds) not in (int, float) or not 0 < seconds < float("inf"):
        raise ValueError("Expected a positive acquisition interval in seconds")
    numerator, denominator = Decimal(str(seconds)).as_integer_ratio()
    windows, remainder = divmod(numerator * 10**12, denominator * integration_window_ps)
    if remainder or windows >= 2**64:
        raise ValueError(f"Set duration must be a whole number of {integration_window_ps} ps windows")
    return windows


def read(path):
    return json.loads(path.read_bytes())


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _line(stream, closed):
    pos = stream.tell()
    data = stream.readline()
    if data.endswith(b'\n'):
        return data
    if data:
        _require(not closed, f"Truncated {stream.name} at {pos}")
        stream.seek(pos)
    return None


def _parents(run, manifest, finished):
    """Follow append-only logs. Hold only out-of-order parent and child counts."""
    number, rid = manifest["config"]["run_number"], manifest["run_id"]
    seq, previous, parents, events = 0, -1, {}, {}
    with ExitStack() as stack:
        def journal(name):
            path = run/name
            while not path.exists() and not finished():
                time.sleep(.1)
            return stack.enter_context(path.open("rb"))

        parent, child, wire, clock = map(journal, (
            "parents.jsonl", "mille/events.jsonl", "builder/wire.jsonl", "builder/acquisition.jsonl"))
        closed = False
        next_check = 0.
        while True:
            if not closed and time.monotonic() >= next_check:
                next_check = time.monotonic()+.2
                if finished():
                    end = read(run/"boundary.json")
                    _require(end["run_id"] == rid, "Mismatched boundary")
                    count = end["accepted"]
                    closed = True
            if closed and seq >= count:
                _require(seq == count and not parents and not events and not _line(parent, True)
                         and not _line(child, True), "Data outside admitted input interval")
                return
            progress = False
            if seq not in parents:
                data = _line(parent, closed)
                if data:
                    item = json.loads(data)
                    key = item["tfID"]
                    _require(key >= seq and key == item["inputSequence"] and key not in parents
                             and item["alignmentVersion"] == 0 and item["run"] == number
                             and item["children"] >= 0, f"Invalid parent TF {key}")
                    parents[key] = item
                    progress = True
            if seq in parents:
                n = parents[seq]["children"]
                group = events.get(seq, {})
                if len(group) < n:
                    data = _line(child, closed)
                    if data:
                        item = json.loads(data)
                        key, idx = item["tf"], item["event"]
                        bucket = events.setdefault(key, {})
                        _require(key >= seq and key == item["sequence"] and item["version"] == 0
                                 and item["run_id"] == rid and item["run"] == number
                                 and idx not in bucket and isinstance(item["tracks"], list),
                                 f"Invalid child {key}/{idx}")
                        bucket[idx] = len(item["tracks"])
                        progress = True
                else:
                    _require(set(group) == set(range(n)), f"Child mismatch for TF {seq}")
                    start = wire.tell()
                    raw = _line(wire, closed)
                    stamp = _line(clock, closed) if raw else None
                    if raw and stamp:
                        frame, tick = json.loads(raw), json.loads(stamp)
                        _require(frame["timeframe_id"] == seq == tick["timeframe_id"]
                                 and len(frame["hits"]) == parents[seq]["hits"]
                                 and tick["run_id"] == rid and tick["run_number"] == number
                                 and type(tick["offset"]) is int and tick["offset"] > previous,
                                 f"Invalid MXTF or clock at TF {seq}")
                        previous = tick["offset"]
                        stop = tick.get("end_offset")
                        _require(stop is None or type(stop) is int and stop >= previous,
                                 f"Invalid acquisition end at TF {seq}")
                        yield seq, previous, stop, sum(group.values()), start, raw
                        del parents[seq]
                        events.pop(seq, None)
                        seq += 1
                        continue
                    wire.seek(start)
            if not progress:
                _require(not closed, f"Missing records at TF {seq}")
                time.sleep(.05)


def _legacy_duration(run, manifest, tf):
    """A pre-end_offset capture can prove the last TF width via its layer log."""
    from mosaixReplayer.subtf_windows import FORMAT, interval

    path = run/"builder/subtf-windows.jsonl"
    if not path.is_file():
        return None
    # Only for timed, legacy EOS. A stopped builder may have extra unadmitted TFs.
    with path.open("rb") as stream:
        line = next(islice(stream, tf, None), b"")
    if not line.endswith(b'\n'):
        return None
    entry = json.loads(line)
    if (entry.get("schema") != FORMAT or entry.get("timeframe_id") != tf
            or entry.get("run_id") != manifest["run_id"]
            or entry.get("run_number") != manifest["config"]["run_number"]
            or entry.get("mode") not in ("periodic-trigger", "hit-correlation")
            or entry["mode"] == "hit-correlation" and entry.get("sync", {}).get("partial") is not False):
        return None
    layers = entry.get("layers", [])
    active = manifest["config"].get("active_layers", range(6))
    if not layers or sorted(c["layer_id"] for c in layers) != sorted(active):
        return None
    # In old logs the relative per-layer origins are unknown. Only a common
    # duration proves the difference between consecutive minimum origins.
    width = layers[0].get("n_window")
    if type(width) is int and all(
            c.get("n_window") == width == interval(c.get("window_begin"), c.get("window_end"))
            for c in layers):
        return width
    return None


def intervals(run, tracks=100, seconds=None, *, finished=lambda: True):
    """Yield inclusive IOVs plus byte offsets. Only the first pass sets the boundaries."""
    run = Path(run)
    manifest = read(run/"manifest.json")
    _require(type(tracks) is int and tracks > 0, "Invalid track limit")
    width = manifest["config"].get("integration_window_ps", 50_000_000)
    windows = None if seconds is None else set_windows(seconds, width)
    row = None
    serial = 0
    for tf, tick, stop, count, start, raw in _parents(run, manifest, finished):
        if row and windows and tick - row["first_window"] >= windows:
            yield dict(row, close_reason="time", wire_sha256=digest.hexdigest())
            row = None
        if row is None:
            row = dict(set_id=serial, first_tf=tf, first_window=tick, selected=0, byte_start=start)
            serial += 1
            digest = hashlib.sha256()
        digest.update(raw)
        row.update(last_tf=tf, last_window=tick, selected=row["selected"]+count, byte_end=start+len(raw))
        if row["selected"] >= tracks:
            yield dict(row, close_reason="tracks", wire_sha256=digest.hexdigest())
            row = None
        elif windows and stop is not None and stop - row["first_window"] >= windows:
            yield dict(row, close_reason="time", wire_sha256=digest.hexdigest())
            row = None
    if row:
        reason = "end"
        if windows and stop is None:
            duration = _legacy_duration(run, manifest, tf)
            if duration is not None and tick + duration - row["first_window"] >= windows:
                reason = "time"
        yield dict(row, close_reason=reason, wire_sha256=digest.hexdigest())


def extract(run, row, dest):
    digest = hashlib.sha256()
    with (run/"builder/wire.jsonl").open("rb") as source, dest.open("xb") as output:
        source.seek(row["byte_start"])
        left = row["byte_end"] - row["byte_start"]
        while left:
            data = source.read(min(left, 1024**2))
            _require(data, "Short MXTF slice")
            output.write(data)
            digest.update(data)
            left -= len(data)
    _require(digest.hexdigest() == row["wire_sha256"], "MXTF input changed after set closure")

"""Join the acquisition journals without ever splitting a parent timeframe."""
from contextlib import ExitStack
from decimal import Decimal
import hashlib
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
                                 and tick["offset"] > previous, f"Invalid MXTF or clock at TF {seq}")
                        previous = tick["offset"]
                        yield seq, previous, sum(group.values()), start, raw
                        del parents[seq]
                        events.pop(seq, None)
                        seq += 1
                        continue
                    wire.seek(start)
            if not progress:
                _require(not closed, f"Missing records at TF {seq}")
                time.sleep(.05)


def intervals(run, tracks=100, seconds=None, *, finished=lambda: True):
    """Yield inclusive IOVs plus byte offsets. Only the first pass sets the boundaries."""
    run = Path(run)
    manifest = read(run/"manifest.json")
    _require(type(tracks) is int and tracks > 0, "Invalid track limit")
    width = manifest["config"].get("integration_window_ps", 50_000_000)
    windows = None if seconds is None else set_windows(seconds, width)
    row = None
    serial = 0
    for tf, tick, count, start, raw in _parents(run, manifest, finished):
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
    if row:
        yield dict(row, close_reason="end", wire_sha256=digest.hexdigest())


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

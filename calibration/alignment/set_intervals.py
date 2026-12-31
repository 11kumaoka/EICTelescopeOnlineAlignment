"""Join the acquisition journals without ever splitting a parent timeframe."""
from contextlib import ExitStack, closing
from decimal import Decimal
import hashlib
from itertools import islice
import json
from pathlib import Path
import time

from calibration.alignment.wire_segments import WireSource, wire_directory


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

        parent, child = map(journal, ("parents.jsonl", "mille/events.jsonl"))
        config = manifest["config"]
        clock = None if config.get("input_mode") == "direct-mxtf" else journal("builder/acquisition.jsonl")
        directory = wire_directory(run, config)
        while not ((directory/"wire/manifest.json").is_file() or (directory/"wire.jsonl").is_file() or finished()):
            time.sleep(.1)
        source = stack.enter_context(closing(WireSource(directory)))
        if "wire_segment_tfs" in config:
            _require((source.limit or 0) == config["wire_segment_tfs"], "Unexpected MXTF segment size")
        wire_end = 0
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
                    # The receiver flushes the projection before admitting the parent.
                    # Direct MXTF contains relative windows only, never a TF clock origin.
                    raw = stamp = None
                    if clock is not None:
                        tick_pos = clock.tell()
                        stamp = _line(clock, closed)
                    if clock is None or stamp:
                        wire, base = source.select(seq)
                        start = base + wire.tell()
                        _require(start == wire_end, f"Discontinuous MXTF at TF {seq}")
                        raw = _line(wire, closed)
                    if raw:
                        wire_end = start + len(raw)
                        frame = json.loads(raw)
                        _require(frame["timeframe_id"] == seq and len(frame["hits"]) == parents[seq]["hits"],
                                 f"Invalid MXTF at TF {seq}")
                        offset = stop = None
                        if clock is not None:
                            tick = json.loads(stamp)
                            offset, stop = tick["offset"], tick.get("end_offset")
                            _require(seq == tick["timeframe_id"] and tick["run_id"] == rid
                                     and tick["run_number"] == number and type(offset) is int and offset > previous,
                                     f"Invalid MXTF or clock at TF {seq}")
                            previous = offset
                            _require(stop is None or type(stop) is int and stop >= offset,
                                     f"Invalid acquisition end at TF {seq}")
                        if source.limit and (seq+1) % source.limit == 0:
                            source.close()  # A paused reader must not pin a released file.
                        yield seq, offset, stop, sum(group.values()), start, raw
                        del parents[seq]
                        events.pop(seq, None)
                        seq += 1
                        continue
                    if clock is not None:
                        clock.seek(tick_pos)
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


def intervals(run, tracks=100, seconds=None, *, finished=lambda: True, observe=None):
    """Yield inclusive IOVs plus byte offsets. Only the first pass sets the boundaries."""
    run = Path(run)
    manifest = read(run/"manifest.json")
    _require(type(tracks) is int and tracks > 0, "Invalid track limit")
    width = manifest["config"].get("integration_window_ps", 50_000_000)
    if seconds is not None and manifest["config"].get("input_mode") == "direct-mxtf":
        raise ValueError("Time-limited sets require acquisition offsets absent from direct MXTF")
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
        if observe is not None:
            observe(tf, row["selected"])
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
    # Standalone pre-Run-Control comparison fixtures may have only a Builder file.
    manifest = run/"manifest.json"
    config = read(manifest)["config"] if manifest.is_file() else {}
    directory = wire_directory(run, config)
    with closing(WireSource(directory)) as source, dest.open("xb") as output:
        for data in source.blocks(row):
            output.write(data)
            digest.update(data)
    _require(digest.hexdigest() == row["wire_sha256"], "MXTF input changed after set closure")

"""Replay a saved MXCR export and synchronization sidecar into the online builder."""
import argparse
from bisect import bisect_left
from fractions import Fraction
from itertools import groupby
import json
import math
from pathlib import Path
import time

from mosaixReplayer.mxcr import decode, read_header, records
from mosaixReplayer.mxcr_export import PROFILE
from mosaixReplayer.mxcr_sync import builder_rows
from mosaixReplayer.online_tf_zmq import send_input
from mosaixReplayer.opaque_replay import MAX_CHUNK, SOURCES
from mosaixReplayer.temp_tf import BOARD, _board_frames, _match_markers, _progress, build_temp_tf
from simulation.timeframe_export import validate_acquisition


def _next_anchor(anchors, position, boundary, last_tick):
    # Both coordinates increase. Only discard anchors behind the TF boundary:
    # a crossing window can require a later tick than the following empty TF.
    while position < len(anchors) and anchors[position][1] < boundary:
        position += 1
    if position == len(anchors):
        return position, None
    if anchors[position][0] >= last_tick:
        return position, anchors[position]
    candidate = bisect_left(anchors, (last_tick,), position)
    return position, anchors[candidate] if candidate < len(anchors) else None


def replay(directory, endpoint, *, interval_ms=0, timeout_ms=10000):
    """Replay a verified finite export, conservatively watermarking closed frames."""
    if not math.isfinite(interval_ms) or interval_ms < 0:
        raise ValueError("interval_ms must be nonnegative")
    manifest = json.loads((directory / "manifest.json").read_text())
    if manifest.get("schema") != PROFILE:
        raise ValueError("Expected the simulated MXCR export profile")
    sync = manifest["sync"]
    normalized = list(builder_rows(directory))
    document = build_temp_tf(normalized, sync["acquisition"])
    settings = {row["source_id"]: row for row in validate_acquisition(sync["acquisition"])}
    by_source = {source: [row for row in normalized if row["source_id"] == source] for source in SOURCES}
    boundaries, _, _ = _board_frames(by_source[BOARD], settings[BOARD])
    board_markers = [row for row in by_source[BOARD] if row["kind"] == "periodic_trigger"]
    raw_rows = {source: [] for source in SOURCES}
    with (directory / sync["file"]).open() as stream:
        for line in stream:
            row = json.loads(line)
            raw_rows[row["source_id"]].append(row)
    normalized_to_raw = {}
    for source in SOURCES:
        indices = [index for index, row in enumerate(raw_rows[source]) if row["kind"] != "counter_reset"]
        if len(indices) != len(by_source[source]):
            raise ValueError(f"{source}: synchronization row count mismatch")
        normalized_to_raw[source] = indices

    raw_packets = {}
    packet_windows = {}
    heads = {}
    chips = {}
    anchors = {}
    for item in manifest["sources"]:
        layer = item["layer"]
        source = f"layer{layer}"
        chips[source] = item["chip"]
        with (directory / item["file"]).open("rb") as stream:
            heads[source] = read_header(stream).raw
            packet_list = list(records(stream))
        raw_packets[source] = [record.raw for record in packet_list]
        decoded_packets = []
        for ordinal, record in enumerate(packet_list):
            decoded = decode(record, verify_checksum=True)
            decoded_packets.append((decoded["window16"], ordinal, decoded["gta"]))
        config = settings[source]
        groups = [(window, [(ordinal, gta) for _, ordinal, gta in group])
                  for window, group in groupby(decoded_packets, key=lambda packet: packet[0])]
        syncs = [row for row in by_source[source] if row["kind"] == "sync_boundary"]
        packet_windows[source] = {}
        group_index = 0
        mask = (1 << min(16, config["window_counter_bits"])) - 1
        for start, end in zip(syncs, syncs[1:]):
            wanted = start["local_sync_count"] & mask
            steps = (end["local_sync_count"] - start["local_sync_count"]) % (1 << config["window_counter_bits"])
            if (steps == 1 and group_index < len(groups) and groups[group_index][0] & mask == wanted):
                packet_windows[source][start["sequence"]] = groups[group_index][1]
                group_index += 1
            else:
                packet_windows[source][start["sequence"]] = ()
        modulus = 2 ** config["timestamp_counter_bits"]
        progress = _progress((row for row in by_source[source] if row["kind"] != "pixel_data"),
                             modulus, min((modulus - 1) // 2, 2 * config["sync_period_ticks"]))
        anchors[source] = _match_markers(progress, boundaries,
                                         Fraction(settings[BOARD]["nominal_hz"], config["nominal_hz"]), 1000)

    def events():
        position = dict.fromkeys(SOURCES, 0)
        sent_packets = dict.fromkeys(SOURCES[:-1], 0)
        unsafe_sources = set()
        cursors = dict.fromkeys(SOURCES[:-1], 0)
        origin = time.monotonic()

        def packet_through(source, last):
            # Send consecutive DATA records in one bounded chunk per layer.
            # Preserve byte order and flush before the referencing sidecar row.
            chunk = bytearray()
            while sent_packets[source] <= last:
                ordinal = sent_packets[source]
                if ordinal >= len(raw_packets[source]):
                    raise ValueError(f"{source}: packet link outside MXCR stream")
                data = raw_packets[source][ordinal]
                if len(chunk) + len(data) > MAX_CHUNK:
                    yield "mxcr", source, bytes(chunk)
                    chunk.clear()
                # One DATA record has at most 65535 two-byte words.
                chunk.extend(data)
                sent_packets[source] += 1
            if chunk:
                yield "mxcr", source, bytes(chunk)

        def rows_through(source, last):
            while position[source] <= last:
                row = raw_rows[source][position[source]]
                if row["kind"] == "pixel_data":
                    yield from packet_through(source, row["packet"])
                yield "sync", source, json.dumps(row, separators=(",", ":")).encode()
                position[source] += 1

        for source in SOURCES[:-1]:
            yield "mxcr", source, heads[source]
        for frame in document["frames"]:
            index = frame["index"]
            cutoffs = {}
            packet_cutoffs = {}
            board_boundary = index + 1
            for source in SOURCES[:-1]:
                layer = frame["layers"][source]
                end_ticks = [window["end_local_tick"] for window in layer["windows"]
                             if window["end_local_tick"] is not None]
                last_tick = max(end_ticks, default=0)
                cursors[source], anchor = _next_anchor(
                    anchors[source], cursors[source], index + 1, last_tick)
                if anchor is not None:
                    board_boundary = max(board_boundary, anchor[1])
                    required = anchor[2]["sequence"]
                else:
                    board_boundary = len(board_markers) - 1
                    required = len(by_source[source]) - 1
                hit_sequences = [hit["sequence"] for window in layer["windows"]
                                 for field in ("hits", "late_hits") for hit in window[field]]
                required = max([required, *hit_sequences])
                cutoffs[source] = normalized_to_raw[source][required] if required >= 0 else -1
                windows = {window["start"]["sequence"]
                           for window in layer["windows"] if window["end"] is not None}
                for window in windows:
                    packets = packet_windows[source].get(window, ())
                    if len(packets) != 12 or {gta for _, gta in packets} != set(range(12)):
                        unsafe_sources.add(source)
                packet_cutoffs[source] = max((ordinal for window in windows
                                              for ordinal, _ in packet_windows[source].get(window, ())),
                                             default=-1)
            board_seq = board_markers[board_boundary]["sequence"]
            cutoffs[BOARD] = normalized_to_raw[BOARD][board_seq]
            yield from rows_through(BOARD, cutoffs[BOARD])
            for source in SOURCES[:-1]:
                yield from packet_through(source, packet_cutoffs[source])
                yield from rows_through(source, cutoffs[source])
            if interval_ms:
                delay = origin + (index + 1) * interval_ms / 1000 - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
            for source in SOURCES:
                if source not in unsafe_sources:
                    yield "watermark", source, json.dumps({"frame": index}).encode()
        for source in SOURCES[:-1]:
            yield from packet_through(source, len(raw_packets[source]) - 1)
        for source in SOURCES:
            yield from rows_through(source, len(raw_rows[source]) - 1)

    send_input(sync, chips, events(), endpoint, timeout_ms, batch=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--endpoint", default="tcp://127.0.0.1:5568")
    parser.add_argument("--interval-ms", type=float, default=0)
    parser.add_argument("--timeout-ms", type=int, default=10000)
    args = parser.parse_args()
    try:
        replay(args.input, args.endpoint, interval_ms=args.interval_ms, timeout_ms=args.timeout_ms)
    except (OSError, KeyError, TypeError, ValueError, TimeoutError) as error:
        parser.exit(1, f"Online replay: {error}\n")


if __name__ == "__main__":
    main()

"""Build TempTFs from one finite session of decoded source observations."""
import argparse
from bisect import bisect_left, bisect_right
from collections import defaultdict
from fractions import Fraction
import json
from pathlib import Path

from geometry.mosaix.cellid import COLUMNS, ROWS, TILES
from mosaixReplayer.opaque_replay import SOURCES
from simulation.timeframe_export import MOSAIX_OBSERVATION_SCHEMA, validate_acquisition

BOARD = SOURCES[-1]
SCHEMA = "mosaix-temp-tf-v1"
FIELDS = {
    "periodic_trigger": {"local_trigger_count"},
    "sync_boundary": {"local_sync_count"},
    "pixel_data": {"local_sync_count", "local_trigger_count", "tile", "pixel_x", "pixel_z", "signal"},
}
BOARD_FIELDS = {"periodic_trigger": {"periodic_id"}, "physics_trigger": {"physics_count", "pattern"}}
COUNTER_WIDTHS = {
    "clock_counter": "timestamp_counter_bits",
    "local_sync_count": "window_counter_bits",
    "local_trigger_count": "trigger_counter_bits",
    "periodic_id": "periodic_counter_bits",
    "physics_count": "physics_counter_bits",
}


def json_observations(directory):
    """Decode the existing MOSAIX JSONL export or opaque replay receiver files."""
    directory = Path(directory)
    for source in SOURCES:
        path = directory / f"{source}.jsonl"
        if not path.exists():
            path = directory / f"{source}.raw"
        if path.exists():
            with path.open(encoding="utf-8") as stream:
                yield from (json.loads(line) for line in stream)


def _validate_row(row, settings):
    source = row["source_id"]
    fields = (BOARD_FIELDS if source == BOARD else FIELDS).get(row["kind"])
    if fields is None or set(row) != fields | {"source_id", "sequence", "kind", "clock_counter", "schema"}:
        raise ValueError(f"Unexpected observation fields for {source}")
    if row["schema"] != MOSAIX_OBSERVATION_SCHEMA or any(
        type(row[field]) is not int or not 0 <= row[field] < 2**64
        for field in fields | {"sequence", "clock_counter"}
    ):
        raise ValueError(f"Invalid observation for {source}")
    for field in (fields | {"clock_counter"}) & COUNTER_WIDTHS.keys():
        if row[field] >= 2 ** settings[source][COUNTER_WIDTHS[field]]:
            raise ValueError(f"{field} out of range for {source}")
    if row["kind"] == "pixel_data" and not (
        row["tile"] < TILES and row["pixel_x"] < COLUMNS and row["pixel_z"] < ROWS
    ):
        raise ValueError(f"Invalid MOSAIX pixel address in {source}")
    return source


def _observed_rows(observations, settings):
    rows = {source: [] for source in SOURCES}
    for row in observations:
        source = _validate_row(row, settings)
        if rows[source] and row["sequence"] <= rows[source][-1]["sequence"]:
            raise ValueError(f"Non-increasing source sequence for {source}")
        rows[source].append(row)
    return rows


def _has_sequence_gap(rows):
    return any(row["sequence"] != index for index, row in enumerate(rows))


def _progress(rows, modulus, bound):
    """Unwrap ordered progress records within the configured acquisition bound."""
    previous = tick = 0
    progress = []
    for row in rows:
        raw = row["clock_counter"]
        if progress:
            delta = (raw - previous) % modulus
            if delta > bound:
                raise ValueError("clock_discontinuity")
            tick += delta
        previous = raw
        progress.append((tick, row))
    return progress


def _frame_index(boundaries, tick):
    index = bisect_right(boundaries, tick) - 1
    return index if 0 <= index < len(boundaries) - 1 else None


def _board_frames(rows, config):
    modulus = 2 ** config["timestamp_counter_bits"]
    period = config["period_ticks"]
    progress = _progress(rows, modulus, min(2 * period, (modulus - 1) // 2))
    markers = [(tick, row) for tick, row in progress if row["kind"] == "periodic_trigger"]
    if len(markers) < 2:
        raise ValueError("At least two observed board periodic markers are required")
    startup = markers[0][1]
    if startup["sequence"] != 0 or startup["periodic_id"] != 0:
        raise ValueError("Missing observed board startup marker")
    ticks = [tick for tick, _ in markers]
    frames = []
    periodic_modulus = 2 ** config["periodic_counter_bits"]
    sequence_gap = _has_sequence_gap(rows)
    for index, ((start, first), (end, last)) in enumerate(zip(markers, markers[1:])):
        steps = (last["periodic_id"] - first["periodic_id"]) % periodic_modulus
        if end <= start or not steps or end - start != steps * period:
            raise ValueError("Inconsistent observed board periodic boundaries")
        issues = []
        if steps != 1:
            issues.append("missing_periodic_boundary")
        if sequence_gap:
            issues.append("observation_sequence_gap")
        frames.append({"index": index, "board_start_tick": start, "board_end_tick": end,
                       "board": {"start": first, "end": last, "physics_triggers": [], "issues": issues},
                       "layers": {}})
    unassigned = []
    for tick, row in progress:
        if row["kind"] == "physics_trigger":
            index = _frame_index(ticks, tick)
            if index is None:
                unassigned.append(row)
            else:
                frames[index]["board"]["physics_triggers"].append(row)
    return ticks, frames, unassigned


def _match_markers(progress, boundaries, ratio, tolerance_ppm):
    # The development acquisition declares a shared startup marker. SYNC may
    # precede it at the same tick. A later first marker cannot anchor a layer.
    markers = [(tick, row) for tick, row in progress if row["kind"] == "periodic_trigger"]
    if not markers or markers[0][0] != 0 or progress[0][1]["sequence"] != 0:
        raise ValueError("missing_startup_anchor")
    anchors = [(0, 0, markers[0][1])]
    for tick, row in markers[1:]:
        previous_tick, previous_index, _ = anchors[-1]
        if tick <= previous_tick:
            raise ValueError("ambiguous_periodic_alignment")
        elapsed = (tick - previous_tick) * ratio
        target = boundaries[previous_index] + elapsed
        margin = elapsed * tolerance_ppm / 1_000_000 + 2 * (1 + ratio)
        if target - margin > boundaries[-1]:
            break
        first = max(previous_index + 1, bisect_left(boundaries, target - margin))
        stop = bisect_right(boundaries, target + margin)
        if first + 1 != stop:
            raise ValueError("ambiguous_periodic_alignment")
        anchors.append((tick, first, row))
    return anchors


def _layer_frames(rows, config, board_hz, boundaries, frames, tolerance_ppm):
    layers = [{"start_marker": None, "end_marker": None, "windows": [], "issues": []}
              for _ in frames]
    unassigned = []
    if not rows:
        for layer in layers:
            layer["issues"].append("no_observations")
        return layers, unassigned

    modulus = 2 ** config["timestamp_counter_bits"]
    ratio = Fraction(board_hz, config["nominal_hz"])
    sync_period = config["sync_period_ticks"]
    try:
        progress = _progress((row for row in rows if row["kind"] != "pixel_data"),
                             modulus, min((modulus - 1) // 2, 2 * sync_period))
        anchors = _match_markers(progress, boundaries, ratio, tolerance_ppm)
    except ValueError as error:
        for layer in layers:
            layer["issues"].append(str(error))
        return layers, rows

    anchor_ticks = [tick for tick, _, _ in anchors]
    matched = {index: row for _, index, row in anchors}
    syncs = [(tick, row) for tick, row in progress if row["kind"] == "sync_boundary"]
    sequence_gap = _has_sequence_gap(rows)

    def board_time(tick):
        index = bisect_right(anchor_ticks, tick) - 1
        if index < 0 or tick > anchor_ticks[-1]:
            return None
        local, boundary, _ = anchors[index]
        if tick == local:
            return Fraction(boundaries[boundary])
        next_tick, next_boundary, _ = anchors[index + 1]
        return boundaries[boundary] + Fraction(
            (tick - local) * (boundaries[next_boundary] - boundaries[boundary]), next_tick - local)

    for index, layer in enumerate(layers):
        layer["start_marker"] = matched.get(index)
        layer["end_marker"] = matched.get(index + 1)
        if layer["start_marker"] is None or layer["end_marker"] is None:
            layer["issues"].append("missing_periodic_marker")
        if sequence_gap:
            layer["issues"].append("observation_sequence_gap")
        if not syncs:
            layer["issues"].append("no_sync_boundaries")

    if syncs and syncs[0][0] > sync_period:
        first_sync = board_time(syncs[0][0])
        first_index = _frame_index(boundaries, first_sync) if first_sync is not None else None
        stop = first_index + 1 if first_index is not None else len(layers)
        for layer in layers[:stop]:
            layer["issues"].append("missing_initial_sync")

    windows_by_close = defaultdict(list)
    window_modulus = 2 ** config["window_counter_bits"]
    for position, (start_tick, start) in enumerate(syncs):
        end_tick, end = syncs[position + 1] if position + 1 < len(syncs) else (None, None)
        start_time = board_time(start_tick)
        end_time = board_time(end_tick) if end is not None else None
        index = _frame_index(boundaries, start_time) if start_time is not None else None
        complete = (end is not None and end_tick - start_tick == sync_period
                    and (end["local_sync_count"] - start["local_sync_count"]) % window_modulus
                    == 1)
        window = {"start": start, "end": end, "start_local_tick": start_tick,
                  "end_local_tick": end_tick, "status": "closed" if complete else "incomplete",
                  "board_start_tick": ([start_time.numerator, start_time.denominator]
                                       if start_time is not None else None),
                  "board_end_tick": ([end_time.numerator, end_time.denominator]
                                     if end_time is not None else None),
                  "hits": [], "late_hits": []}
        if index is None:
            unassigned.append(window)
        else:
            layers[index]["windows"].append(window)
        if complete:
            key = (end["clock_counter"], start["local_sync_count"])
            windows_by_close[key].append(window)
        elif index is not None:
            issue = "missing_sync_boundary" if end is not None else "open_window"
            affected_end = _frame_index(boundaries, end_time) if end_time is not None else None
            stop = affected_end + 1 if affected_end is not None else len(layers)
            for layer in layers[index:stop]:
                if issue not in layer["issues"]:
                    layer["issues"].append(issue)

    progress_index = 0
    unmatched_hit = False
    for hit in rows:
        if hit["kind"] != "pixel_data":
            continue
        while progress_index + 1 < len(progress) and progress[progress_index + 1][1]["sequence"] < hit["sequence"]:
            progress_index += 1
        key = (hit["clock_counter"], hit["local_sync_count"])
        candidates = windows_by_close[key]
        if len(candidates) != 1 or candidates[0]["end"]["sequence"] >= hit["sequence"]:
            unassigned.append(hit)
            unmatched_hit = True
        else:
            window = candidates[0]
            field = "late_hits" if progress[progress_index][0] > window["end_local_tick"] else "hits"
            window[field].append(hit)
    if unmatched_hit:
        for layer in layers:
            layer["issues"].append("unmatched_hit")
    return layers, unassigned


def build_temp_tf(observations, acquisition, *, tolerance_ppm=1000):
    """Consume decoded rows in per-source sequence order; inter-source order is irrelevant."""
    if type(tolerance_ppm) is not int or not 0 <= tolerance_ppm < 1_000_000:
        raise ValueError("Clock tolerance must be in [0, 1000000) ppm")
    settings = {source["source_id"]: source for source in validate_acquisition(acquisition)}
    if set(settings) != set(SOURCES) or settings[BOARD]["kind"] != "board":
        raise ValueError("Expected six MOSAIX layers and one trigger board")
    rows = _observed_rows(observations, settings)
    boundaries, frames, board_unassigned = _board_frames(rows[BOARD], settings[BOARD])
    unassigned = {BOARD: board_unassigned}
    for source in SOURCES[:-1]:
        layers, unassigned[source] = _layer_frames(
            rows[source], settings[source], settings[BOARD]["nominal_hz"], boundaries, frames, tolerance_ppm)
        for frame, layer in zip(frames, layers):
            frame["layers"][source] = layer

    for frame in frames:
        layers = frame["layers"].values()
        windows = [window for layer in layers for window in layer["windows"]]
        frame["has_late_data"] = any(window["late_hits"] for window in windows)
        frame["completeness"] = ("incomplete" if frame["board"]["issues"]
                                 or any(layer["issues"] for layer in layers) else "complete")
        has_payload = frame["board"]["physics_triggers"] or any(
            window["hits"] or window["late_hits"] for window in windows)
        frame["occupancy"] = ("nonempty" if has_payload else
                              "empty" if frame["completeness"] == "complete" else "unknown")
    return {"schema": SCHEMA, "acquisition": acquisition, "clock_tolerance_ppm": tolerance_ppm,
            "frames": frames, "unassigned": unassigned}


def build_mxcr_temp_tf(directory, *, tolerance_ppm=1000):
    """Build from the six verified MXCR streams and their synchronization sidecar."""
    from mosaixReplayer.mxcr_sync import builder_rows

    directory = Path(directory)
    manifest = json.loads((directory / "manifest.json").read_text())
    return build_temp_tf(builder_rows(directory), manifest["sync"]["acquisition"],
                         tolerance_ppm=tolerance_ppm)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mxcr", type=Path, required=True, help="MXCR export directory")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--clock-tolerance-ppm", type=int, default=1000)
    args = parser.parse_args()
    try:
        document = build_mxcr_temp_tf(args.mxcr, tolerance_ppm=args.clock_tolerance_ppm)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(document, stream, sort_keys=True, separators=(",", ":"), allow_nan=False)
            stream.write("\n")
        print(f"{len(document['frames'])} TempTFs")
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.exit(1, f"TempTF: {error}\n")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Offline timing reference; this is neither MOSAIX MXCR nor MSRAW binary I/O.

This standard-library-only model separates monotonic simulation truth time in
integer picoseconds from independent board/sensor clocks. Values in the example
configuration are assumptions, not a statement about the installed hardware.

Clock ticks use exact Fraction arithmetic and floor quantization. A scheduled
tick occurs at the first integer picosecond reaching that oscillator tick
(ceiling). The board marker at truth time zero is an explicit startup anchor.
Sensor SYNC edges use independent window phase on the absolute oscillator;
they are not aligned by the board startup marker. All detector counters are
finite-width modulo values; only transport sequence is an unbounded ordinal.
Counter
reset changes only the timestamp counter; it never resets oscillator phase,
the periodic schedule, the local SYNC count or the received-trigger count.

At equal truth times: counter resets apply before sampling; board periodic,
sensor periodic, sensor SYNC, then physics-trigger events are recorded. Physics
input is in [0, final_boundary), so a trigger on an interior boundary follows
that periodic marker. Observations are ordered by event time, never raw counter.

No ROOT, pixel digitization, busy/veto, jitter, transport or detector RAW encoding
is implemented. Observation JSONL is an explicitly provisional reference schema.
Its absence of pixel data must not be interpreted as a hardware empty-pixel flag.
"""

from __future__ import annotations

import argparse
import copy
from dataclasses import dataclass
from fractions import Fraction
import json
from pathlib import Path
from typing import Any


PS_PER_SECOND = 1_000_000_000_000
PPB = 1_000_000_000
CONFIG_SCHEMA = "mosaix-offline-timing-config-v1"
OBSERVATION_SCHEMA = "mosaix-offline-timing-observation-v1"
SCOPE = "offline timing reference; not MXCR/MSRAW/ROOT/ZeroMQ compatible"


def integer(value: Any, name: str, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    if minimum is not None and value < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return value


def ceil_fraction(value: Fraction) -> int:
    return -(-value.numerator // value.denominator)


def counter_modulus(width_bits: Any, name: str) -> int:
    integer(width_bits, name, 1)
    if width_bits > 64:
        raise ValueError(f"{name} must be in 1..64")
    return 1 << width_bits


@dataclass(frozen=True)
class CounterReset:
    """An explicit simulation-side timestamp-counter reset, not a RAW marker."""

    time_ps: int
    value: int = 0


@dataclass(frozen=True)
class ClockReading:
    """Only raw_counter may enter observations; other fields are truth only."""

    raw_counter: int
    unwrapped_counter: int
    true_wrap_count: int
    true_counter_epoch: int


@dataclass(frozen=True)
class ClockDomain:
    """Exact, stateless clock sampling that is independent of chunk boundaries.

    effective_hz = nominal_hz * (1 + drift_ppb / 1e9).
    phase_ps shifts oscillator edge times. initial_counter is the sampled value
    at t=0, before any explicit reset scheduled at t=0. A reset latches its value
    at the given truth time and subsequent existing oscillator edges increment
    it. Absolute oscillator ticks are never reset.
    """

    nominal_hz: int
    width_bits: int
    drift_ppb: int = 0
    phase_ps: int = 0
    initial_counter: int = 0
    resets: tuple[CounterReset, ...] = ()

    def __post_init__(self) -> None:
        integer(self.nominal_hz, "nominal_hz", 1)
        counter_modulus(self.width_bits, "width_bits")
        integer(self.drift_ppb, "drift_ppb")
        if self.drift_ppb <= -PPB:
            raise ValueError("drift_ppb must leave a positive clock frequency")
        integer(self.phase_ps, "phase_ps")
        self._validate_counter(self.initial_counter, "initial_counter")
        previous = -1
        for reset in self.resets:
            if not isinstance(reset, CounterReset):
                raise ValueError("resets must contain CounterReset objects")
            integer(reset.time_ps, "reset time_ps", 0)
            self._validate_counter(reset.value, "reset value")
            if reset.time_ps <= previous:
                raise ValueError("reset times must be strictly increasing")
            previous = reset.time_ps

    def _validate_counter(self, value: int, name: str) -> None:
        integer(value, name, 0)
        if value >= self.modulus:
            raise ValueError(f"{name} must be smaller than 2**width_bits")

    @property
    def modulus(self) -> int:
        return 1 << self.width_bits

    @property
    def ticks_per_ps(self) -> Fraction:
        return Fraction(self.nominal_hz * (PPB + self.drift_ppb),
                        PPB * PS_PER_SECOND)

    def oscillator_ticks(self, time_ps: int) -> int:
        integer(time_ps, "time_ps", 0)
        ticks = self.ticks_per_ps * (time_ps + self.phase_ps)
        return ticks.numerator // ticks.denominator

    def time_of_elapsed_tick(self, elapsed_tick: int) -> int:
        """First integer ps for a tick relative to the t=0 oscillator sample.

        elapsed_tick=0 deliberately returns the startup anchor t=0, even when
        t=0 lies between physical oscillator edges. Counter reset has no effect.
        """
        integer(elapsed_tick, "elapsed_tick", 0)
        if elapsed_tick == 0:
            return 0
        target = self.oscillator_ticks(0) + elapsed_tick
        return max(0, self.time_of_oscillator_tick(target))

    def time_of_oscillator_tick(self, oscillator_tick: int) -> int:
        """Ceiling inverse for an absolute oscillator edge; may return t < 0.

        Unlike the board startup helper, this never inserts a t=0 anchor or
        subtracts the integer oscillator phase. It is suitable for local SYNC.
        """
        integer(oscillator_tick, "oscillator_tick")
        return ceil_fraction(Fraction(oscillator_tick) / self.ticks_per_ps
                             - self.phase_ps)

    def sample(self, time_ps: int) -> ClockReading:
        integer(time_ps, "time_ps", 0)
        anchor, value, epoch = 0, self.initial_counter, 0
        for reset in self.resets:
            if reset.time_ps > time_ps:
                break
            anchor, value = reset.time_ps, reset.value
            epoch += 1
        unwrapped = value + self.oscillator_ticks(time_ps) - self.oscillator_ticks(anchor)
        return ClockReading(unwrapped % self.modulus, unwrapped,
                            unwrapped // self.modulus, epoch)

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> ClockDomain:
        resets = tuple(CounterReset(item["time_ps"], item.get("value", 0))
                       for item in config.get("counter_resets", []))
        return cls(nominal_hz=config["nominal_hz"],
                   width_bits=config["width_bits"],
                   drift_ppb=config.get("drift_ppb", 0),
                   phase_ps=config.get("phase_ps", 0),
                   initial_counter=config.get("initial_counter", 0),
                   resets=resets)


@dataclass
class ReferenceRun:
    observations: dict[str, list[dict[str, Any]]]
    truth: list[dict[str, Any]]
    manifest: dict[str, Any]


def simulate(config: dict[str, Any]) -> ReferenceRun:
    """Construct a small reference run in memory; no real-time rate is claimed.

    A single board supplies N+1 periodic boundaries for N intended intervals.
    Sensor omissions suppress only the configured periodic reception, not local
    clock progress or SYNC boundaries. The output does not claim whether a
    hardware readout would emit empty DATA records.
    """
    config = copy.deepcopy(config)
    if not isinstance(config, dict) or config.get("schema") != CONFIG_SCHEMA:
        raise ValueError(f"config schema must be {CONFIG_SCHEMA!r}")
    if config.get("profile") != "assumed" or config.get("assumed_configuration") is not True:
        raise ValueError("profile must be 'assumed' and assumed_configuration must be true")
    frame_count = integer(config["frame_count"], "frame_count", 1)
    board_config = config["board"]
    if not isinstance(board_config, dict):
        raise ValueError("board must be an object")
    board = ClockDomain.from_config(board_config)
    board_id = board_config["source_id"]
    periodic_modulus = counter_modulus(board_config["periodic_counter_bits"],
                                       "periodic_counter_bits")
    physics_modulus = counter_modulus(board_config["physics_counter_bits"],
                                      "physics_counter_bits")
    period = integer(board_config["period_ticks"], "period_ticks", 1)
    if Fraction(period) / board.ticks_per_ps < 1:
        raise ValueError("the periodic interval must be at least one integer ps")
    boundaries = [board.time_of_elapsed_tick(k * period)
                  for k in range(frame_count + 1)]
    stop_ps = boundaries[-1]
    sensor_configs = config.get("sensors", [])
    if (not isinstance(sensor_configs, list) or not sensor_configs or
            any(not isinstance(item, dict) for item in sensor_configs)):
        raise ValueError("sensors must be a nonempty list of objects")
    all_configs = [board_config, *sensor_configs]
    source_ids = [item["source_id"] for item in all_configs]
    if any(not isinstance(name, str) or not name or
           any(char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
               for char in name) for name in source_ids):
        raise ValueError("source_id must contain only letters, digits, '_' or '-'")
    if len(set(source_ids)) != len(source_ids):
        raise ValueError("source_id values must be unique")
    clocks = {board_id: board}
    trigger_moduli: dict[str, int] = {}
    window_moduli: dict[str, int] = {}
    for item in sensor_configs:
        source = item["source_id"]
        clocks[source] = ClockDomain.from_config(item)
        trigger_moduli[source] = counter_modulus(item["trigger_counter_bits"],
                                                 "trigger_counter_bits")
        window_moduli[source] = counter_modulus(item["window_counter_bits"],
                                                "window_counter_bits")
    for source, clock in clocks.items():
        if any(reset.time_ps > stop_ps for reset in clock.resets):
            raise ValueError(f"counter reset for {source} lies after final boundary")

    # (truth time, tie priority, source id, insertion ordinal, kind, payload).
    events: list[tuple[int, int, str, int, str, dict[str, Any]]] = []
    initial_windows: dict[str, dict[str, Any]] = {}

    def add(time_ps: int, priority: int, source: str, kind: str,
            **payload: Any) -> None:
        events.append((time_ps, priority, source, len(events), kind, payload))

    for source, clock in clocks.items():
        for reset in clock.resets:
            add(reset.time_ps, 0, source, "counter_reset", reset_value=reset.value)
    for marker_id, time_ps in enumerate(boundaries):
        add(time_ps, 1, board_id, "periodic_trigger", board_periodic_id=marker_id)
    for item in sensor_configs:
        source = item["source_id"]
        clock = clocks[source]
        missed_values = item.get("missed_periodic_ids", [])
        missed = set()
        for value in missed_values:
            integer(value, "missed_periodic_id", 0)
            if value > frame_count or value in missed:
                raise ValueError("missed_periodic_ids must be unique boundary indices")
            missed.add(value)
        for marker_id, time_ps in enumerate(boundaries):
            add(time_ps, 2, source, "periodic_trigger",
                board_periodic_id=marker_id, received=marker_id not in missed)
        sync_period = integer(item["sync_period_ticks"], "sync_period_ticks", 1)
        sync_phase = integer(item["sync_phase_ticks"], "sync_phase_ticks", 0)
        if sync_phase >= sync_period:
            raise ValueError("sync_phase_ticks must be smaller than sync_period_ticks")
        if Fraction(sync_period) / clock.ticks_per_ps < 1:
            raise ValueError("the SYNC interval must be at least one integer ps")
        # Boundaries are absolute oscillator ticks phase + k * period. In
        # particular, a whole number of clock ticks in phase_ps is preserved.
        position_at_start = ((clock.ticks_per_ps * clock.phase_ps - sync_phase)
                             / sync_period)
        initial_index = position_at_start.numerator // position_at_start.denominator
        initial_tick = sync_phase + initial_index * sync_period
        initial_windows[source] = {
            "true_window_index": initial_index,
            "start_time_ps": clock.time_of_oscillator_tick(initial_tick),
            "end_time_ps": clock.time_of_oscillator_tick(initial_tick + sync_period),
            "partial_at_start": position_at_start.denominator != 1,
        }
        add(0, 0, source, "initial_window_state", **initial_windows[source])
        first_index = ceil_fraction(position_at_start)
        position_at_end = ((clock.ticks_per_ps * (stop_ps + clock.phase_ps)
                            - sync_phase) / sync_period)
        last_index = position_at_end.numerator // position_at_end.denominator
        for window_index in range(first_index, last_index + 1):
            tick = sync_phase + window_index * sync_period
            add(clock.time_of_oscillator_tick(tick), 3, source,
                "sync_boundary", true_window_index=window_index)
    physics_inputs = config.get("physics_triggers", [])
    if (not isinstance(physics_inputs, list) or
            any(not isinstance(item, dict) for item in physics_inputs)):
        raise ValueError("physics_triggers must be a list of objects")
    for position, trigger in enumerate(physics_inputs):
        time_ps = integer(trigger["time_ps"], "physics time_ps", 0)
        pattern = integer(trigger["pattern"], "physics pattern", 0)
        if time_ps >= stop_ps:
            raise ValueError("physics triggers must lie in [0, final_boundary)")
        add(time_ps, 4, board_id, "physics_trigger", pattern=pattern,
            input_index=position)

    observations: dict[str, list[dict[str, Any]]] = {name: [] for name in source_ids}
    truth: list[dict[str, Any]] = []
    received_count = {item["source_id"]: 0 for item in sensor_configs}
    physics_count = 0
    for time_ps, _, source, _, kind, payload in sorted(events):
        reading = clocks[source].sample(time_ps)
        truth_record = {"truth_event_index": len(truth), "truth_time_ps": time_ps,
                        "source_id": source, "kind": kind, **payload,
                        "clock_counter": reading.raw_counter,
                        "unwrapped_counter": reading.unwrapped_counter,
                        "true_wrap_count": reading.true_wrap_count,
                        "true_counter_epoch": reading.true_counter_epoch,
                        "observation_sequence": None}
        truth.append(truth_record)
        if kind in ("counter_reset", "initial_window_state") or payload.get("received") is False:
            continue
        records = observations[source]
        record = {"schema": OBSERVATION_SCHEMA, "source_id": source,
                  "sequence": len(records), "kind": kind,
                  "clock_counter": reading.raw_counter}
        if kind == "periodic_trigger" and source == board_id:
            record["periodic_id"] = payload["board_periodic_id"] % periodic_modulus
        elif kind == "periodic_trigger":
            received_count[source] += 1
            record["local_trigger_count"] = received_count[source] % trigger_moduli[source]
            truth_record["true_received_trigger_count"] = received_count[source]
        elif kind == "sync_boundary":
            record["local_sync_count"] = payload["true_window_index"] % window_moduli[source]
        elif kind == "physics_trigger":
            physics_count += 1
            record.update(physics_count=physics_count % physics_modulus,
                          pattern=payload["pattern"])
            truth_record["true_physics_count"] = physics_count
        truth_record["observation_sequence"] = record["sequence"]
        records.append(record)

    manifest = {
        "schema": "mosaix-offline-timing-manifest-v1",
        "scope": SCOPE,
        "profile": "assumed",
        "assumed_configuration": True,
        "hardware_compatibility_verified": False,
        "truth_only_configuration": config,
        "truth_only_run_extent_ps": [0, stop_ps],
        "truth_only_initial_windows": initial_windows,
        "truth_file": "truth.jsonl",
        "observation_files": {source: f"observed/{source}.jsonl" for source in source_ids},
        "observation_counts": {source: len(records) for source, records in observations.items()},
        "conventions": {
            "clock_quantization": "floor; scheduled edge time rounded up to integer ps",
            "clock_reset": "explicit timestamp counter reset only; oscillator phase and other counters unchanged",
            "periodic_trigger": "one board schedule; does not reset any timestamp counter",
            "startup_and_end": "marker at t=0; N+1 boundaries for N intervals",
            "sensor_sync": "absolute oscillator tick = sync_phase_ticks + k * sync_period_ticks; no artificial t=0 SYNC",
            "initial_windows": "windows starting before t=0 are partial; this information stays in truth and manifest",
            "finite_counters": "timestamp, local SYNC, local trigger, board periodic and physics counters have separate configured widths; modulo arithmetic",
            "counter_origins": "board periodic starts at 0; physics and received-trigger counts increment on receipt from 0; window index follows local oscillator phase",
            "ties": "reset before sampling, board periodic, sensor periodic, sensor SYNC, physics",
            "physics_extent": "[0, final_boundary)",
            "observed_order": "event order, never sorted by finite raw timestamp",
            "reference_fields": "JSON fields describe this model, not verified hardware wire fields",
        },
        "not_implemented": ["ROOT I/O", "MXCR/MSRAW binary encoding", "pixel digitization",
                            "busy/veto/dead time", "jitter", "propagation delay",
                            "ZeroMQ/network replay", "clock-phase reset", "resets of counters other than timestamp",
                            "frame building"],
    }
    return ReferenceRun(observations, truth, manifest)


def write_run(run: ReferenceRun, out_dir: Path) -> None:
    """Write a new directory; refuse an existing output to avoid mixing runs."""
    out_dir.mkdir(parents=True, exist_ok=False)
    (out_dir / "observed").mkdir()

    def jsonl(path: Path, records: list[dict[str, Any]]) -> None:
        with path.open("x", encoding="utf-8") as handle:
            for record in records:
                handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")

    for source, records in run.observations.items():
        jsonl(out_dir / "observed" / f"{source}.jsonl", records)
    jsonl(out_dir / "truth.jsonl", run.truth)
    with (out_dir / "manifest.json").open("x", encoding="utf-8") as handle:
        json.dump(run.manifest, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        with args.config.open(encoding="utf-8") as handle:
            config = json.load(handle)
        run = simulate(config)
        write_run(run, args.out_dir)
    except (ValueError, KeyError, TypeError, OSError) as error:
        parser.error(str(error))
    print(json.dumps({"scope": SCOPE, "profile": "assumed", "assumed_configuration": True,
                      "output": str(args.out_dir),
                      "observation_counts": run.manifest["observation_counts"]},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

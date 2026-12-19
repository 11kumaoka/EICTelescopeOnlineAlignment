"""Bounded LocalClock input retention and ordered handoff to the fixed-width TF builder."""
from __future__ import annotations

from collections import Counter, OrderedDict, deque
from dataclasses import dataclass
from heapq import heappop, heappush
from math import isfinite
from time import monotonic

from .hit_time import Calibration, CalibrationConfig
from .mxcr_local_time import LocalClock, LocalObservation


@dataclass(frozen=True)
class Corrected:
    calibration_id: int
    window: int
    observation: LocalObservation


@dataclass(frozen=True)
class Watermark:
    layer: int
    offset: int
    begin: int  # declared acquisition start, corrected
    end: int    # exclusive corrected frontier


@dataclass(frozen=True)
class Progress:
    calibration_id: int
    sequence: int
    planes: tuple[Watermark, ...]
    final: bool


@dataclass(frozen=True)
class Batch:
    # If false, the caller still owns the offered record.
    accepted: bool
    observations: tuple = ()
    controls: tuple = ()  # (layer, heartbeat or trigger), never handed to TF construction
    progress: Progress | None = None


class HitSynchronizer:
    """Single-consumer owner of one calibration attempt and the subsequent stream.

    Feed records in wire order per layer. poll() must also run during idle periods.
    Failed attempts retain their input for inspection or external archiving.
    """

    def __init__(self, cfg: CalibrationConfig, audit, *, start=0, calibration_id=1,
                 max_records=2_000_000, max_bytes=192 << 20, max_hold_s=10.,
                 lag=4, now=monotonic, local_starts=None):
        if (any(type(v) is not int or v <= 0 for v in (max_records, max_bytes, calibration_id))
                or not isfinite(max_hold_s) or max_hold_s <= 0):
            raise ValueError('Invalid buffer limits or calibration ID')
        self.cfg, self.audit, self.now = cfg, audit, now
        self.max_records, self.max_bytes, self.max_hold_s = max_records, max_bytes, max_hold_s
        self.calibration_id = calibration_id
        self.starts = dict.fromkeys(cfg.layers, 0) if local_starts is None else dict(local_starts)
        if (set(self.starts) != set(cfg.layers)
                or any(type(v) is not int or v < 0 for v in self.starts.values())):
            raise ValueError('Expected a local acquisition start for every layer')
        self.stops = self.starts.copy()
        self.sequence = 0
        self.job = Calibration(cfg, start, now=now)
        self.clocks = {i: LocalClock(i, self._clock_event, lag=lag,
                                     max_records=max_records, max_bytes=max_bytes) for i in cfg.layers}
        self._held = OrderedDict()
        self._pending = {i: deque() for i in cfg.layers}
        self._queues = {i: [] for i in cfg.layers}
        self._controls = []
        self._seen = set()
        self.stats = Counter()
        self.closed = False
        self.reason = None
        self._transition('BUFFERING', 'start')

    def _transition(self, state, reason):
        self.state, self.reason = state, reason
        self.audit(dict(state=state, reason=reason, calibration_id=self.calibration_id,
                        elapsed_s=self.now()-self.job.started, records=len(self._held),
                        raw_bytes=self.stats['bytes']))

    def _clock_event(self, event):
        self.audit(dict(event, calibration_id=self.calibration_id))

    def retained(self):
        """Iterate original (layer, record) pairs still owned, in reception order."""
        for layer, record, _ in self._held.values():
            yield layer, record

    def poll(self):
        if self.closed or self.state in ('FAILED', 'RESYNCHRONIZING'):
            return self.state
        result = self.job.poll()
        if result and result['status'] != 'synchronized':
            self._transition('FAILED', result['status'])
        elif self._held and self.now()-next(iter(self._held.values()))[2] >= self.max_hold_s:
            self._transition('FAILED', 'hold_timeout')
        return self.state

    def _clock_error(self, reason):
        # Never continue on a guessed epoch. A caller must explicitly start a new attempt.
        self._transition('RESYNCHRONIZING' if self.state == 'SYNCHRONIZED' else 'FAILED', reason)
        return Batch(True)

    def restart(self, *, start=0, local_starts=None):
        """Return a fresh epoch. The old object stays frozen with all withheld input."""
        if self.state not in ('FAILED', 'RESYNCHRONIZING'):
            raise RuntimeError('Cannot replace a live attempt')
        self.closed = True
        return HitSynchronizer(self.cfg, self.audit, start=start, calibration_id=self.calibration_id+1,
                               max_records=self.max_records, max_bytes=self.max_bytes,
                               max_hold_s=self.max_hold_s, lag=next(iter(self.clocks.values())).lag,
                               now=self.now, local_starts=local_starts)

    def feed(self, layer, record):
        if layer not in self.clocks or record.kind not in (1, 2, 3, 4):
            raise ValueError('Inactive plane or unknown MXCR record')
        if self.closed or self.poll() in ('FAILED', 'RESYNCHRONIZING'):
            return Batch(False)
        size = self.stats['bytes'] + len(record.raw)
        if len(self._held) >= self.max_records or size > self.max_bytes:
            self._transition('FAILED', 'buffer_limit')
            return Batch(False)
        seq = self.stats['accepted']
        arrival = self.now()
        self._held[seq] = layer, record, arrival
        self.stats['accepted'] += 1
        self.stats['bytes'] = size
        self.stats['peak_records'] = max(self.stats['peak_records'], len(self._held))
        self.stats['peak_bytes'] = max(self.stats['peak_bytes'], size)
        if record.kind in (1, 4):
            self._pending[layer].append(seq)
        else:
            self._controls.append(seq)

        clock = self.clocks[layer]
        if clock.blocked or clock.epoch != 0:
            return self._clock_error('invalid_clock')
        # Drain the entire heartbeat before releasing anything. A rejected row
        # invalidates the serial-to-observation mapping for this attempt.
        duplicate = False
        for obs in clock.feed(record):
            if clock.stats['unresolved']:
                continue
            token = self._pending[layer].popleft()
            if self._held[token][1] is not obs.record:
                raise RuntimeError('LocalClock changed record order')
            if obs.window < self.starts[layer]:
                return self._clock_error('before_acquisition')
            self.stops[layer] = max(self.stops[layer], obs.window + 1)
            key = (layer, obs.window, obs.record.raw)
            if key in self._seen:
                duplicate = True
                continue
            self._seen.add(key)
            heappush(self._queues[layer], (obs.window, token, obs))
            if self.state != 'SYNCHRONIZED':
                self.job.observe(obs, profile=clock.profile)
        if clock.blocked or clock.stats['unresolved']:
            return self._clock_error('invalid_clock')
        if duplicate:
            return self._clock_error('duplicate_packet')
        if record.kind != 3:
            return Batch(True)
        if self.state != 'SYNCHRONIZED':
            if self.state == 'BUFFERING':
                self._transition('CALIBRATING', 'first_anchor')
            result = self.job.advance(clock, heartbeat_at=arrival)
            if self.poll() == 'FAILED' or result is None:
                return Batch(True)
            self._transition('SYNCHRONIZED', 'validated')
            for rows in self.job.samples.values():
                rows.clear()
        if self.poll() == 'FAILED':
            return Batch(True)
        # Future records can still have window == anchor - lag.
        return self._release(final=False)

    def _remove(self, seq):
        layer, record, _ = self._held.pop(seq)
        self.stats['bytes'] -= len(record.raw)
        return layer, record

    def _release(self, *, final):
        planes = []
        for i, clock in self.clocks.items():
            shift = self.job.result['offsets'][i]
            stop = max(clock.anchor, self.stops[i]) if final else clock.anchor - clock.lag
            planes.append(Watermark(i, shift, self.starts[i]-shift, stop-shift))
        boundary = min(p.end for p in planes)
        self.sequence += 1
        progress = Progress(self.calibration_id, self.sequence, tuple(planes), final)
        ready = []
        for i, queue in self._queues.items():
            shift = self.job.result['offsets'][i]
            while queue and (final or queue[0][0]-shift < boundary):
                _, seq, obs = heappop(queue)
                ready.append((self.job.corrected_window(obs), seq, obs))
        ready.sort()
        rows = []
        for window, seq, obs in ready:
            self._remove(seq)
            self._seen.remove((obs.layer, obs.window, obs.record.raw))
            rows.append(Corrected(self.calibration_id, window, obs))
        controls = tuple(self._remove(seq) for seq in self._controls)
        self._controls.clear()
        self.stats['released'] += len(rows)
        self.stats['controls'] += len(controls)
        return Batch(True, tuple(rows), controls, progress)

    def finish(self):
        """All planes at EOS. A tail without a closing heartbeat remains unassigned."""
        if self.closed or self.poll() in ('FAILED', 'RESYNCHRONIZING'):
            return Batch(False)
        self.closed = True
        for clock in self.clocks.values():
            clock.finish()
        if any(c.stats['unresolved'] for c in self.clocks.values()):
            self._transition('FAILED', 'unresolved_tail')
        elif self.state != 'SYNCHRONIZED':
            self._transition('FAILED', 'insufficient_coverage')
        else:
            return self._release(final=True)
        return Batch(False)

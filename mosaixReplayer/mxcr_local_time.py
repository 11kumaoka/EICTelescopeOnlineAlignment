"""Trigger-independent local Window reconstruction for one decoded MXCR stream."""
from __future__ import annotations

from collections import Counter, defaultdict, deque
from dataclasses import dataclass

from geometry.mosaix.cellid import MAX_LAYERS
from .mxcr import FormatError, Record, ReadoutStatusRecord, decode


def unwrap_candidates(window16, lower, upper, modulus=65536):
    """First congruent integer and candidate count in an inclusive interval."""
    first = lower + (window16 - lower) % modulus
    return first, max(0, (upper - first) // modulus + 1)


@dataclass(frozen=True)
class LocalObservation:
    layer: int
    epoch: int
    window: int
    record: Record | ReadoutStatusRecord
    late: bool = False


class LocalClock:
    """One instance per physical plane. Drain feed() before the next call.

    Only HEARTBEAT provides absolute bounds. STATUS constrains the same GTA's
    DATA within those bounds. A status is never a watermark or a reset marker.
    """

    def __init__(self, layer, audit, *, lag=4, max_records=300_000,
                 max_bytes=32 << 20, profile='plane0-20261217'):
        if (type(layer) is not int or not 0 <= layer < MAX_LAYERS or type(lag) is not int
                or not 0 <= lag < 128 or any(type(v) is not int or v <= 0
                                             for v in (max_records, max_bytes))):
            raise ValueError('Invalid plane, reorder bound or buffer limit')
        self.layer, self.audit, self.profile = layer, audit, profile
        self.lag, self.max_records, self.max_bytes = lag, max_records, max_bytes
        self.epoch = 0
        self.stats = Counter()
        self.pending = []
        self.pending_bytes = 0
        self.anchor = None
        self.blocked = False
        self.previous = {}
        self.high = {}
        self.recent = defaultdict(set)

    def _report(self, reason, **fields):
        self.stats[reason] += 1
        self.audit(dict(layer=self.layer, epoch=self.epoch, reason=reason, **fields))

    def _discard(self, reason):
        if self.pending:
            self._report(reason, count=len(self.pending), first=self.pending[0].offset,
                         last=self.pending[-1].offset)
            self.stats['unresolved'] += len(self.pending)
            self.pending.clear()
            self.pending_bytes = 0

    def reset(self, *, offset):
        """Caller-confirmed epoch boundary only. Never splice the two timelines."""
        self._discard('unresolved_before_reset')
        self._report('confirmed_reset', offset=offset, previous=self.anchor)
        self.epoch += 1
        self.anchor = None
        self.blocked = False
        self.previous.clear()
        self.high.clear()
        self.recent.clear()

    def finish(self):
        self._discard('unbracketed_tail')

    def feed(self, record):
        if record.kind == 2:
            self.stats['ignored_trigger'] += 1
            return
        if record.kind == 3:
            yield from self._heartbeat(record)
            return
        if record.kind not in (1, 4):
            raise ValueError('Expected decoded MXCR record')
        self.stats['data' if record.kind == 1 else 'status'] += 1
        if self.blocked:
            self.stats['quarantined'] += 1
            self.stats['unresolved'] += 1
            return
        key = record.kind, record.tile_raw
        previous = self.previous.get(key)
        self.previous[key] = record.window16
        # Diagnostic only: sparse forward gaps can also exceed half a turn.
        if previous is not None and (record.window16 - previous) % 65536 >= 32768:
            self._report('backward_or_gap', kind=record.kind, gta=record.tile_raw,
                         offset=record.offset, previous=previous, current=record.window16)
        size = self.pending_bytes + len(record.raw)
        if len(self.pending) >= self.max_records or size > self.max_bytes:
            self._discard('buffer_limit')
            self.blocked = True
            self.stats['unresolved'] += 1
            self._report('overflow', offset=record.offset, bytes=size)
            raise BufferError('Local clock requires a new epoch after overflow')
        self.pending.append(record)
        self.pending_bytes = size

    def _heartbeat(self, record):
        upper = record.sync64_raw - 1
        self.stats['heartbeat'] += 1
        if self.blocked:
            return
        if upper < 0 or (self.anchor is not None and upper < self.anchor):
            self._report('heartbeat_regression_or_reset', offset=record.offset,
                         previous=self.anchor, current=upper)
            self._discard('unresolved_at_regression')
            self.blocked = True
            return
        if upper == self.anchor:
            self._report('duplicate_heartbeat', offset=record.offset, window=upper)
            return
        lower = max(0, (self.anchor or 0) - self.lag)
        self.stats['peak_records'] = max(self.stats['peak_records'], len(self.pending))
        self.stats['peak_bytes'] = max(self.stats['peak_bytes'], self.pending_bytes)
        # Only independently unambiguous, monotone STATUS can bound nearby DATA.
        future = defaultdict(deque)
        for r in self.pending:
            if r.kind == 4:
                w, count = unwrap_candidates(r.window16, lower, upper)
                q = future[r.tile_raw]
                last = q[-1][1] if q else self.high.get((4, r.tile_raw), -1)
                if count == 1 and w > last:
                    q.append((r, w))
        for r in self.pending:
            tile = r.tile_raw
            lo, hi = lower, upper
            q = future[tile]
            if r.kind == 4:
                if q and q[0][0] is r:
                    q.popleft()
            else:
                lo = max(lo, self.high.get((4, tile), 0) - self.lag)
                if q:
                    hi = min(hi, q[0][1] + self.lag)
            w, count = unwrap_candidates(r.window16, lo, hi)
            if count != 1:
                self._reject(r, 'ambiguous_window' if count else 'outside_bounds',
                             lower=lo, upper=hi, candidates=count)
                continue
            if r.kind == 1:
                try:
                    packet = decode(r, profile=self.profile, verify_checksum=True)
                except FormatError as exc:
                    self._reject(r, 'invalid_data', detail=exc.reason)
                    continue
                if packet['tru_status']:
                    self._reject(r, 'nonzero_tru', status=packet['tru_status'])
                    continue
                # Check the chip byte independently against the status bracket.
                # If it aliases, the validated MXCR wrapper supplies bits 8..15.
                first, n = unwrap_candidates(packet['window8'], lo, hi, 256)
                if not n or (n == 1 and first != w):
                    self._reject(r, 'chip_window_conflict', lower=lo, upper=hi)
                    continue
                self.stats['unique_low8' if n == 1 else 'wrapper_required'] += 1
            key = r.kind, tile
            high = self.high.get(key, -1)
            late = w < high or (r.kind == 1 and self.anchor is not None and w < self.anchor)
            if w < high and (r.kind == 4 or high - w > self.lag):
                self._reject(r, 'counter_regression', previous=high, window=w)
                continue
            if w in self.recent[key]:
                if r.kind == 4:
                    self._reject(r, 'duplicate_status', window=w)
                    continue
                self._report('repeated_data_window', gta=tile, offset=r.offset, window=w)
            if w > high:
                if high >= 0:
                    for bits in (8, 16):
                        self.stats[f'wrap{bits}_kind{r.kind}'] += (w >> bits) - (high >> bits)
                self.high[key] = w
                self.recent[key] = {x for x in self.recent[key] if x >= w - self.lag}
            self.recent[key].add(w)
            if late:
                self._report('late_data', offset=r.offset, gta=tile, window=w)
            self.stats['resolved_data' if r.kind == 1 else 'resolved_status'] += 1
            yield LocalObservation(self.layer, self.epoch, w, r, late)
        self.pending.clear()
        self.pending_bytes = 0
        self.anchor = upper

    def _reject(self, record, reason, **fields):
        self.stats['unresolved'] += 1
        self._report(reason, offset=record.offset, kind=record.kind, gta=record.tile_raw,
                     window16=record.window16, **fields)

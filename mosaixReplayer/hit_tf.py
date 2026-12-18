"""Trigger-free, integer Window timeframes from HitSynchronizer batches."""
from __future__ import annotations

from dataclasses import dataclass

from .hit_buffer import Batch, Corrected
from .hit_time import CalibrationConfig


@dataclass(frozen=True)
class Coverage:
    layer: int
    begin: int
    end: int
    # (corrected Window, GTA) inside the observed interval only.
    missing: tuple
    suppressed_or_unknown: tuple


@dataclass(frozen=True)
class HitFrame:
    tf_id: int
    calibration_id: int
    begin: int
    end: int
    coverage: tuple[Coverage, ...]
    observations: tuple[Corrected, ...]  # DATA and STATUS in stable time order

    @property
    def partial(self):
        return any(c.begin != self.begin or c.end != self.end for c in self.coverage)


class FixedTFBuilder:
    """One serial TF ID space across successive calibration attempts.

    Supply the same phase-enabled configuration to HitSynchronizer. Expected
    tiles are explicit even for suppressed input. A gap in that mode is
    ambiguous unless the source independently reports loss.
    """

    def __init__(self, cfg: CalibrationConfig, tiles, *, suppressed, tf_width_us=600,
                 max_advance_windows=100_000):
        if cfg.phase_tolerance is None:
            raise ValueError('Enable phase estimation for hit TF generation')
        if (type(tf_width_us) is not int or tf_width_us <= 0
                or tf_width_us * 10**6 % cfg.window_ps):
            raise ValueError('TF width must span a positive integer number of Windows')
        self.width = tf_width_us * 10**6 // cfg.window_ps
        if type(max_advance_windows) is not int or max_advance_windows <= 0:
            raise ValueError('Invalid progress bound')
        self.max_advance = max_advance_windows
        self.tiles = {i: tuple(v) for i, v in tiles.items()}
        if type(suppressed) is bool:
            suppressed = dict.fromkeys(cfg.layers, suppressed)
        if (set(self.tiles) != set(cfg.layers) or not isinstance(suppressed, dict)
                or set(suppressed) != set(cfg.layers)
                or any(type(v) is not bool for v in suppressed.values())
                or any(not v or len(set(v)) != len(v)
                       or any(type(t) is not int or not 0 <= t < 12 for t in v)
                       for v in self.tiles.values())):
            raise ValueError('Specify readout mode and active GTAs for each layer')
        self.suppressed = suppressed.copy()
        self.next_id = 0
        self._last_id = 0
        self._previous = None
        self._pending = []
        self._losses = set()
        self._begin = None

    def abort(self):
        """Quarantine unfinished records on failure. Never publish them in a new epoch."""
        rows = tuple(self._pending)
        self._pending.clear()
        self._losses.clear()
        self._previous = None
        self._begin = None
        return rows

    def consume(self, batch: Batch, *, known_losses=()):
        """Report independently known absent (layer, corrected Window, GTA)
        slots alongside the release covering them, including in suppressed mode.
        """
        losses = set(known_losses)
        p = batch.progress
        if not batch.accepted:
            raise ValueError('Rejected input')
        if p is None:
            if batch.observations or losses:
                raise ValueError('Observations without progress')
            return ()
        planes = {m.layer: m for m in p.planes}
        if set(planes) != set(self.tiles) or len(planes) != len(p.planes):
            raise ValueError('Incomplete or repeated watermark')
        prev = self._previous
        if prev is None:
            if p.sequence != 1 or p.calibration_id <= self._last_id:
                raise ValueError('Stale or incomplete calibration')
            lower = min(m.begin for m in p.planes)
            begin = lower // self.width * self.width
        else:
            if p.calibration_id != prev.calibration_id or p.sequence != prev.sequence + 1:
                raise ValueError('Skipped, repeated or mixed release')
            for old in prev.planes:
                m = planes[old.layer]
                if (old.begin, old.offset) != (m.begin, m.offset) or m.end < old.end:
                    raise ValueError('Watermark regression or changed correction')
            lower = min(m.end for m in prev.planes)
            begin = self._begin

        frontier = (max if p.final else min)(m.end for m in p.planes)
        if frontier - lower > self.max_advance:
            raise ValueError('Excessive watermark advance')
        for i, w, t in losses:
            if (i not in planes or t not in self.tiles[i] or type(w) is not int
                    or not max(lower, planes[i].begin) <= w < min(frontier, planes[i].end)):
                raise ValueError('Loss outside current release')
        for row in batch.observations:
            obs = row.observation
            m = planes[obs.layer]
            if (row.calibration_id != p.calibration_id or row.window != obs.window - m.offset
                    or not max(lower, m.begin) <= row.window < min(frontier, m.end)
                    or obs.record.kind not in (1, 4)
                    or (obs.record.kind == 1 and obs.record.tile_raw not in self.tiles[obs.layer])):
                raise ValueError('Invalid, late or out-of-order observation')
            if obs.record.kind == 1 and (obs.layer, row.window, obs.record.tile_raw) in losses:
                raise ValueError('Reported missing DATA is present')
            lower = row.window

        self._losses.update(losses)
        rows = self._pending
        rows.extend(batch.observations)
        frames = []
        cursor = 0
        while begin + self.width <= frontier or (p.final and begin < frontier):
            end = begin + self.width
            first = cursor
            while cursor < len(rows) and rows[cursor].window < end:
                cursor += 1
            chunk = tuple(rows[first:cursor])
            coverage = self._coverage(begin, end, planes, chunk)
            frames.append(HitFrame(self.next_id, p.calibration_id, begin, end, coverage, chunk))
            self.next_id += 1
            begin = end
        del rows[:cursor]
        self._losses = {key for key in self._losses if key[1] >= begin}
        self._last_id = p.calibration_id
        self._previous = None if p.final else p
        self._begin = begin
        return tuple(frames)

    def _coverage(self, begin, end, planes, rows):
        present = {(r.observation.layer, r.window, r.observation.record.tile_raw)
                   for r in rows if r.observation.record.kind == 1}
        coverage = []
        for i, tiles in self.tiles.items():
            m = planes[i]
            a = min(end, max(begin, m.begin))
            b = max(a, min(end, m.end))
            missing, unknown = [], []
            for w in range(a, b):
                for t in tiles:
                    key = i, w, t
                    if key not in present:
                        if self.suppressed[i] and key not in self._losses:
                            unknown.append((w, t))
                        else:
                            missing.append((w, t))
            coverage.append(Coverage(i, a, b, tuple(missing), tuple(unknown)))
        return tuple(coverage)

"""Trigger-free integer Window calibration. The correlation kernel has no MXCR dependency."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from itertools import combinations
from math import floor, isfinite, sqrt
from statistics import median
from time import monotonic

from geometry.mosaix.cellid import LAYERS, MAX_LAYERS, MIN_LAYERS
from .mxcr import decode
from .mxcr_local_time import LocalClock


@dataclass(frozen=True)
class CalibrationConfig:
    layers: tuple = tuple(range(LAYERS))
    reference: int = 0
    radius: int = 512
    window_ps: int = 50_000_000
    calibration_ms: int = 100
    timeout_s: float = 5.0
    hot_fraction: float = 0.25
    min_pairs: int = 20
    min_sigma: float = 6.0
    min_margin: int = 10
    # None retains the original single-bin test.
    phase_tolerance: float | None = None

    def __post_init__(self):
        if self.phase_tolerance is not None and not 0 < self.phase_tolerance < .5:
            raise ValueError('Phase tolerance must be smaller than half a Window')
        if (not MIN_LAYERS <= len(self.layers) <= MAX_LAYERS or len(set(self.layers)) != len(self.layers)
                or any(type(i) is not int or not 0 <= i < MAX_LAYERS for i in self.layers)
                or type(self.reference) is not int or self.reference not in self.layers):
            raise ValueError(f'Expected {MIN_LAYERS} to {MAX_LAYERS} distinct planes including the reference')
        if (any(type(k) is not int or k <= 0 for k in
                (self.radius, self.window_ps, self.calibration_ms, self.min_pairs, self.min_margin))
                or not 0 < self.hot_fraction <= 1 or not isfinite(self.timeout_s)
                or self.timeout_s <= 0 or not isfinite(self.min_sigma) or self.min_sigma <= 0
                or self.windows < self.min_pairs):
            raise ValueError('Invalid calibration settings')

    @property
    def windows(self):
        return (self.calibration_ms * 10**9 + self.window_ps - 1) // self.window_ps

    def intervals(self, start):
        # Non-reference differences may reach 2R. Guard both ends and keep
        # a further 2R gap so the same particle cannot enter both samples.
        n, r = self.windows, self.radius
        return [(a, a + n) for a in (start + 2*r, start + n + 8*r)]


_popcount = getattr(int, 'bit_count', lambda x: bin(x).count('1'))


def _bits(windows, start, stop):
    return sum(1 << (w-start) for w in windows if start <= w < stop)


def _split_score(counts, radius, cfg):
    """Fit a contiguous signal, excluding both bins from the competing peak."""
    center = max(range(len(counts)), key=counts.__getitem__)
    neighbors = [j for j in (center-1, center+1) if 0 <= j < len(counts)]
    partner = max(neighbors, key=counts.__getitem__)
    side = [v for j, v in enumerate(counts) if j not in (center, partner)]
    bg = median(side)
    sigma = max(1., sqrt(bg), sqrt(sum((v-bg)**2 for v in side)/len(side)))
    signal = [center]
    if counts[partner]-bg >= 3*sigma:
        signal.append(partner)
    # A distant split peak must also compete as a unit. Count only significant
    # neighbors, so a background fluctuation does not win a second vote.
    outside = [j for j in range(len(counts)) if j not in signal]
    def excess(j):
        return max(0., counts[j]-bg)

    def competing(j):
        adjacent = [k for k in (j-1, j+1) if 0 <= k < len(counts) and k not in signal]
        extra = max((excess(k) for k in adjacent), default=0.)
        return excess(j) + (extra if extra >= 3*sigma else 0.)

    rival = max(outside, key=lambda j: (competing(j), counts[j]))
    mass = sum(excess(j) for j in signal)
    margin = mass-competing(rival)
    strength = mass/(sigma*sqrt(len(signal)))
    reasons = []
    if mass < cfg.min_pairs:
        reasons.append('low_count')
    if strength < cfg.min_sigma:
        reasons.append('weak_peak')
    if margin < cfg.min_margin or counts[center]-counts[rival] < cfg.min_margin:
        reasons.append('competing_peak')
    phase = sum((j-radius)*excess(j) for j in signal)/mass if mass and margin > 0 else None
    return dict(first_lag=-radius, counts=counts, lag=None if phase is None else floor(phase+.5),
                phase=phase, signal_bins=sorted(j-radius for j in signal), excess=mass,
                peak=counts[center], background=bg, scatter=sigma, strength=strength,
                competitor_lag=rival-radius, competitor=counts[rival], competitor_excess=competing(rival),
                margin=margin, reasons=reasons)


def correlate(left, right, interval, radius, cfg):
    """C_ab(d) counts occupied pairs at w and w+d. Inputs are sets of Window IDs."""
    lo, hi = interval
    n = hi-lo
    a = _bits(left, lo, hi)
    b = _bits(right, lo-radius, hi+radius)
    counts = [_popcount(a & (b >> i)) for i in range(2*radius+1)]
    if cfg.phase_tolerance is not None:
        return _split_score(counts, radius, cfg)
    top = max(counts)
    idx = counts.index(top)
    second = max((i for i in range(len(counts)) if i != idx), key=counts.__getitem__)
    side = counts[:idx] + counts[idx+1:]
    background = median(side)
    # Use the larger of off-peak scatter and a Poisson noise floor.
    sigma = max(1., sqrt(background), sqrt(sum((v-background)**2 for v in side)/len(side)))
    strength = (top-background)/sigma
    reasons = []
    if top < cfg.min_pairs:
        reasons.append('low_count')
    if strength < cfg.min_sigma:
        reasons.append('weak_peak')
    if top-counts[second] < cfg.min_margin:
        reasons.append('competing_peak')
    # Do not advertise the left edge as a measured offset on a flat histogram.
    lag = idx-radius if top > counts[second] else None
    return dict(first_lag=-radius, counts=counts, lag=lag, peak=top,
                background=background, scatter=sigma, strength=strength,
                competitor_lag=second-radius, competitor=counts[second],
                margin=top-counts[second], reasons=reasons)


def estimate(samples, cfg, start=0, *, expired=lambda: False):
    """samples[plane][window] holds a set of binary pixel addresses."""
    ref = cfg.reference
    layers = [ref] + sorted(set(cfg.layers)-{ref})
    pairs = list(combinations(layers, 2))
    phases, failures = {}, []
    proposal = {ref: 0}
    for name, interval in zip(('calibration', 'validation'), cfg.intervals(start)):
        lo, hi = interval[0]-2*cfg.radius, interval[1]+2*cfg.radius
        phase = phases[name] = dict(interval=interval, support=(lo, hi), layers={}, pairs={})
        occupied = {}
        for layer in layers:
            rows = {w: pixels for w, pixels in samples[layer].items() if lo <= w < hi}
            freq = Counter(pixel for pixels in rows.values() for pixel in pixels)
            hot = {p for p, count in freq.items() if count > cfg.hot_fraction*(hi-lo)}
            occupied[layer] = {w for w, pixels in rows.items() if pixels-hot}
            phase['layers'][layer] = dict(occupied=len(occupied[layer]), hot_pixels=len(hot))
        for a, b in pairs:
            if expired():
                raise TimeoutError
            radius = cfg.radius if a == ref else 2*cfg.radius
            score = correlate(occupied[a], occupied[b], interval, radius, cfg)
            key = f'{a}-{b}'
            phase['pairs'][key] = score
            if name == 'calibration' and a == ref:
                proposal[b] = score.get('phase', score['lag'])
            # The second interval can veto, never retune, the first solution.
            measured = score.get('phase', score['lag'])
            if proposal[b] is not None and proposal[a] is not None:
                expected = proposal[b]-proposal[a]
                if measured is None or abs(measured-expected) > (cfg.phase_tolerance or 0):
                    score['reasons'].append('inconsistent_lag')
            if score['reasons']:
                failures.append(f'{name}/{key}')
    return dict(phases=phases, failed_pairs=failures,
                phase_offsets=None if failures or cfg.phase_tolerance is None else proposal,
                offsets=None if failures else {i: floor(v+.5) for i, v in proposal.items()},
                status='ambiguous' if failures else 'synchronized')


class Calibration:
    """One attempt. Clock owners drain observe() then call advance() after a heartbeat."""

    def __init__(self, cfg, start=0, *, now=monotonic):
        if type(start) is not int or start < 0:
            raise ValueError('Expected a nonnegative local Window origin')
        self.cfg, self.start, self.now = cfg, start, now
        self.stop = cfg.intervals(start)[1][1] + 2*cfg.radius
        self.samples = {i: defaultdict(set) for i in cfg.layers}
        self.epochs, self.ready, self.first = {}, {}, {}
        self.started = now()
        self.result = None

    def _expired(self):
        return self.now()-self.started >= self.cfg.timeout_s

    def _finish(self, status, compute=0., **fields):
        elapsed = self.now()-self.started
        if elapsed >= self.cfg.timeout_s:
            status = 'timeout'
            fields['offsets'] = fields['phase_offsets'] = None
        self.result = dict(config=asdict(self.cfg), status=status, start=self.start, stop=self.stop,
                           timing=dict(first_heartbeat_s=dict(self.first), ready_s=dict(self.ready),
                                       anchor_wait_s=max(self.ready.values()) if len(self.ready)==len(self.samples) else None,
                                       physical_ms=self.cfg.windows*self.cfg.window_ps/1e9,
                                       support_ms=(self.stop-self.start)*self.cfg.window_ps/1e9,
                                       compute_s=compute, elapsed_s=elapsed), **fields)
        self.result.setdefault('offsets', None)
        self.result.setdefault('phase_offsets', None)
        self.result['intervals'] = dict(zip(('calibration', 'validation'),
                                            self.cfg.intervals(self.start)))
        offsets = self.result['offsets']
        self.result['offsets_us'] = (None if offsets is None else
                                     {i: d*self.cfg.window_ps/1e6 for i, d in offsets.items()})
        return self.result

    def poll(self):
        """Call even during idle periods. A timed out attempt never commits offsets."""
        if self.result is None and self._expired():
            return self._finish('timeout')
        return self.result

    def _epoch(self, layer, epoch):
        if layer not in self.samples:
            raise ValueError('Inactive plane')
        return self.epochs.setdefault(layer, epoch) == epoch

    def corrected_window(self, obs):
        """Return the reference-plane coordinate without changing the local record."""
        if not self.result or self.result['status'] != 'synchronized':
            raise RuntimeError('No confirmed calibration')
        if self.epochs.get(obs.layer) != obs.epoch:
            raise ValueError('Observation outside calibrated planes or epochs')
        return obs.window - self.result['offsets'][obs.layer]

    def observe(self, obs, *, profile='plane0-20261217'):
        if self.poll() is not None:
            return
        if not self._epoch(obs.layer, obs.epoch):
            self._finish('epoch_change')
            return
        if obs.record.kind != 1 or not self.start <= obs.window < self.stop:
            return
        packet = decode(obs.record, profile=profile)
        if packet['pixels']:
            self.samples[obs.layer][obs.window].update(
                (obs.record.tile_raw, x, y) for _, x, y in packet['pixels'])

    def feed(self, clock: LocalClock, record, *, received_at=None):
        """Drain one decoded record. Batch receivers can timestamp before draining clocks."""
        if self.poll() is not None:
            return self.result
        if not self._epoch(clock.layer, clock.epoch) or clock.blocked:
            return self._finish('invalid_clock')
        arrival = self.now() if received_at is None else received_at
        if not self.started <= arrival <= self.now():
            raise ValueError('Expected a monotonic arrival time within this attempt')
        try:
            for obs in clock.feed(record):
                self.observe(obs, profile=clock.profile)
        except BufferError:
            # LocalClock already audited the overflow and blocked its epoch.
            if not clock.blocked:
                raise
            return self._finish('invalid_clock', overflow_layer=clock.layer)
        if record.kind == 3:
            return self.advance(clock, heartbeat_at=arrival)
        return self.poll()

    def advance(self, clock: LocalClock, *, heartbeat_at=None):
        if self.poll() is not None:
            return self.result
        if not self._epoch(clock.layer, clock.epoch) or clock.blocked:
            return self._finish('invalid_clock')
        if clock.anchor is None:
            return None
        elapsed = (self.now() if heartbeat_at is None else heartbeat_at)-self.started
        self.first.setdefault(clock.layer, elapsed)
        # A later heartbeat may still resolve DATA as early as anchor-lag.
        if clock.anchor-clock.lag >= self.stop:
            self.ready.setdefault(clock.layer, elapsed)
        if len(self.ready) != len(self.samples):
            return None
        tick = self.now()
        try:
            result = estimate(self.samples, self.cfg, self.start, expired=self._expired)
        except TimeoutError:
            return self._finish('timeout', self.now()-tick)
        return self._finish(compute=self.now()-tick, **result)

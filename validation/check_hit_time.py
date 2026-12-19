"""Validate hit-time calibration on trigger-free simulated MXCR. Truth stays in this driver."""
import argparse
from collections import defaultdict
from io import BytesIO
import json
from math import floor
from pathlib import Path
import random
import time

from mosaixReplayer.hit_time import Calibration, CalibrationConfig
from mosaixReplayer.mxcr import HEARTBEAT_HEADER, iter_records
from mosaixReplayer.mxcr_export import data_record
from mosaixReplayer.mxcr_local_time import LocalClock

TRUTH = [0, 3, -2, 5, -7, 263]
PROFILE = dict(info_high=1, field=0, sequence_modulus=256, flags=0)
RATE = 2500
HZ = 20000  # 50 us
CASES = {
    # beam rate, independent noise rate per plane, efficiency, hot pixel, suppression
    'ideal': (RATE, 0, 1., False, False),
    'noise': (RATE, 500, 1., False, False),
    'efficiency': (RATE, 500, .80, False, False),
    'hot': (RATE, 500, .80, True, False),
    'suppressed': (RATE, 500, .80, True, True),
    'four': (RATE, 500, .80, True, True),
    'no_beam': (0, 0, 1., False, True),
    'noise_only': (0, RATE, 1., False, True),
}


def arrivals(rng, rate, *, continuous=False):
    if rate:
        t = rng.expovariate(rate)
        while t < 1:
            yield t*HZ if continuous else int(t*HZ)
            t += rng.expovariate(rate)


def streams(layers, seed, beam, noise, efficiency, hot, suppress, *, offsets=TRUTH):
    particles = list(arrivals(random.Random(seed), beam, continuous=True))
    for layer in layers:
        rng = random.Random(1000*seed+layer)
        hits = defaultdict(set)
        for w in particles:
            if rng.random() < efficiency:
                x, y = rng.randrange(154), rng.randrange(443)
                hits[floor(w+offsets[layer])].update(((x, y), (x+1, y)))
        for w in arrivals(rng, noise):
            hits[w].add((rng.randrange(155), rng.randrange(443)))
        if hot:
            for w in range(HZ):
                if rng.random() < .4:
                    hits[w].add((155, 443))
        # One simulated GTA per plane. Switch suppression only at serialization.
        raw = bytearray()
        for w in range(HZ):
            pixels = hits.get(w, ())
            if pixels or not suppress:
                raw.extend(data_record(0, w, w, pixels, PROFILE, tag_offset=0))
        yield layer, bytes(raw)


def replay(cfg, inputs, paced):
    clocks = {i: LocalClock(i, lambda row: None) for i in cfg.layers}
    job = Calibration(cfg)
    if job.stop + max(c.lag for c in clocks.values()) > HZ:
        raise ValueError('Requested support exceeds the one-second simulation')
    for i, raw in inputs:
        for record in iter_records(BytesIO(raw)):
            if job.feed(clocks[i], record) is not None:
                break
        if job.result is not None:
            break
    if paced and job.poll() is None:
        time.sleep(max(0., min(1., cfg.timeout_s)-(time.monotonic()-job.started)))
    # The complete batch arrives together. Measure the wait before decoding pending DATA.
    arrived = time.monotonic()
    heartbeat = next(iter_records(BytesIO(HEARTBEAT_HEADER.pack(3, 0, 0, HZ+1))))
    for clock in clocks.values():
        if job.feed(clock, heartbeat, received_at=arrived) is not None:
            break
    if job.result is None:
        raise RuntimeError('Insufficient heartbeat coverage for selected calibration intervals')
    result = job.result
    result['local_clock'] = {i: dict(c.stats) for i, c in clocks.items()}
    for c in clocks.values():
        if c.stats['ignored_trigger'] or (c.stats['unresolved'] and result['status'] != 'invalid_clock'):
            raise AssertionError(c.stats)
    return result


def plot(out, name, report):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    pairs = report['phases']['calibration']['pairs']
    fig, axes = plt.subplots(len(pairs)//3, 3, figsize=(14, len(pairs)*.69+1),
                             layout='constrained', squeeze=False)
    for ax, key in zip(axes.flat, pairs):
        for phase, color in [('validation', '#de782c'), ('calibration', '#165689')]:
            q = report['phases'][phase]['pairs'][key]
            start = q['first_lag']
            edges = [i-.5 for i in range(start, 2-start)]
            ax.stairs(q['counts'], edges, color=color, linewidth=.7, label=phase)
        peak = 'tied' if q['lag'] is None else f"{q['lag']:+d}"
        ax.set_title(f"L{key.replace('-', ' / L')}     peak {peak}     pairs {q['peak']}", fontsize=10)
        ax.set_ylim(bottom=0)
        ax.spines[['top', 'right']].set_visible(False)
    axes[0, 0].legend(fontsize=7, loc='upper right')
    fig.suptitle(f"MXCR  |  {name}  |  {report['status']}  |  50 µs per Window")
    fig.supxlabel('Local Window difference (second plane − first plane)')
    fig.supylabel('Coincident occupied Windows')
    fig.savefig(out/f'{name}.png', dpi=135)
    plt.close(fig)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output', required=True, type=Path)
    p.add_argument('--seed', type=int, default=1729)
    p.add_argument('--timeout', type=float, default=5.)
    p.add_argument('--case', choices=CASES, action='append', help='Repeat for a subset')
    p.add_argument('--reference-layer', type=int, help='Default 0, or 2 in the four-plane case')
    p.add_argument('--radius', type=int, default=512, help='Reference search half-width in Windows')
    p.add_argument('--calibration-ms', type=int, default=100)
    p.add_argument('--min-pairs', type=int, default=20)
    p.add_argument('--no-plots', action='store_true')
    args = p.parse_args()
    configs = {}
    for name in args.case or CASES:
        reference = args.reference_layer
        if reference is None:
            reference = 2 if name == 'four' else 0
        try:
            cfg = CalibrationConfig(layers=(0, 1, 2, 4) if name == 'four' else tuple(range(6)),
                                    reference=reference, radius=args.radius, timeout_s=args.timeout,
                                    calibration_ms=args.calibration_ms, min_pairs=args.min_pairs)
        except ValueError as exc:
            p.error(f'{name}: {exc}')
        configs[name] = cfg

    out = args.output
    out.mkdir()
    summary = {}
    failures = []
    comparison = {}
    for name, cfg in configs.items():
        params = CASES[name]
        inputs = list(streams(cfg.layers, args.seed, *params))
        try:
            result = replay(cfg, inputs, name == 'ideal')
        except ValueError as exc:
            p.error(str(exc))
        if name in ('hot', 'suppressed'):
            comparison[name] = result.get('phases')
        expected = {i: TRUTH[i]-TRUTH[cfg.reference] for i in cfg.layers} if params[0] else None
        actual = result['offsets']
        errors = {i: actual[i]-expected[i] for i in cfg.layers} if actual and expected else None
        in_range = bool(expected) and max(map(abs, expected.values())) <= cfg.radius
        passed = (actual == (expected if in_range else None)
                  and result['status'] == ('synchronized' if in_range else 'ambiguous'))
        result['simulation'] = dict(seed=args.seed, beam_hz=params[0], noise_hz=params[1],
                                    efficiency=params[2], hot_probability=.4 if params[3] else 0.,
                                    suppression=params[4], paced=name == 'ideal',
                                    expected=expected, error=errors, passed=passed)
        (out/f'{name}.json').write_text(json.dumps(result, indent=2)+'\n')
        summary[name] = {k: v for k, v in result.items() if k not in ('phases', 'local_clock')}
        print(name, result['status'], actual, result['timing'], flush=True)
        if not passed:
            failures.append(name)
        if not args.no_plots and 'phases' in result:
            plot(out, name, result)
    (out/'summary.json').write_text(json.dumps(summary, indent=2)+'\n')
    if failures:
        raise SystemExit(f'Calibration checks failed: {failures}. See {out}/summary.json')
    if len(comparison) == 2 and comparison['hot'] != comparison['suppressed']:
        raise AssertionError('Suppression changed correlation histograms')


if __name__ == '__main__':
    main()

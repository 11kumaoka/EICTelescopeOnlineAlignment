"""Trigger-free phase scan with continuous particle arrivals and integer MXCR stamps."""
import argparse
import json
from pathlib import Path

from mosaixReplayer.hit_time import CalibrationConfig
from validation.check_hit_time import CASES, replay, streams

OFFSETS = [0., 3.25, -2.4, 5.5, -7.7, 263.6]


def plot(output, result, truth):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    fig, axes = plt.subplots(2, 3, figsize=(12, 6), layout='constrained')
    for i, ax in enumerate(axes.flat[:5], 1):
        for name, shift, color in [('calibration', -.2, '#145c87'), ('validation', .2, '#d25a24')]:
            score = result['phases'][name]['pairs'][f'0-{i}']
            center = round(truth[i])
            bins = range(center-3, center+4)
            ax.bar([b+shift for b in bins], [score['counts'][b-score['first_lag']] for b in bins],
                   width=.39, color=color, label=name)
        ax.axvline(truth[i], color='black', ls=':', label='truth')
        ax.set_title(f"L0 / L{i}    estimate {result['phase_offsets'][i]:+.3f}")
        ax.set_xticks(list(bins))
    axes.flat[5].axis('off')
    axes.flat[5].legend(*axes.flat[0].get_legend_handles_labels(), loc='center')
    fig.supxlabel('Local Window difference')
    fig.supylabel('Coincident occupied Windows')
    fig.savefig(output/'phase.png', dpi=150)
    plt.close(fig)


def main(out, seed):
    out.mkdir()
    summary = {}
    for name in ('ideal', 'suppressed', 'four', 'no_beam', 'noise_only'):
        cfg = CalibrationConfig(phase_tolerance=.25, layers=(0, 1, 2, 4) if name=='four' else tuple(range(6)))
        raw = list(streams(cfg.layers, seed, *CASES[name], offsets=OFFSETS))
        result = replay(cfg, raw, False)
        expected = {i: OFFSETS[i] for i in cfg.layers} if CASES[name][0] else None
        phases = result['phase_offsets']
        errors = {i: phases[i]-expected[i] for i in cfg.layers} if phases and expected else None
        result['simulation'] = dict(seed=seed, truth=expected, error=errors)
        (out/f'{name}.json').write_text(json.dumps(result, indent=2)+'\n')
        summary[name] = {k: result[k] for k in ('simulation','status','phase_offsets','offsets','failed_pairs')}
        print(name, summary[name], flush=True)
        if expected:
            if not errors or max(map(abs, errors.values())) > .15:
                raise AssertionError(name)
            if any(type(v) is not int for v in result['offsets'].values()):
                raise AssertionError('Noninteger correction')
            if name == 'ideal':
                for phase in result['phases'].values():
                    if phase['pairs']['0-3']['signal_bins'] != [5, 6]:
                        raise AssertionError('Missing half-Window split')
                plot(out, result, expected)
        elif phases is not None or result['offsets'] is not None or result['status'] != 'ambiguous':
            raise AssertionError(name)
    (out/'summary.json').write_text(json.dumps(summary, indent=2)+'\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--seed', type=int, default=1729)
    args = parser.parse_args()
    main(args.output, args.seed)

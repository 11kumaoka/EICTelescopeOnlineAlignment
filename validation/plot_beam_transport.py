"""Plot generated primaries and per-layer SimTrackerHits from EDM4hep ROOT."""

import argparse
from collections import Counter
import math
from pathlib import Path
import xml.etree.ElementTree as ET

import numpy as np

from research_common import REPO, digest, write_json
from simulation.beam_profile import load_beam_profile
from simulation.digitization import bit_fields, decode


PHASE_KEYS = ('beam_x_mm', 'beam_y_mm', 'incident_x_mrad', 'incident_y_mrad')
BEAM_KEYS = (*PHASE_KEYS, 'momentum_gev_c')
AXIS_LABELS = ('Beam X [mm]', 'Beam Y [mm]', 'Incident angle X [mrad]',
               'Incident angle Y [mrad]', 'Momentum magnitude [GeV/c]')
INK = '#18354A'
BLUE = '#176F94'
ACCENT = '#AD482E'


def readout_layers(geometry):
    """Read layer/system bit fields and declared detector layers from the compact XML."""
    root = ET.parse(geometry).getroot()
    definitions = {readout.get('name'): readout.findtext('id', '').strip()
                   for readout in root.findall('./readouts/readout')}
    fields_by_readout, detectors, layers = {}, {}, set()
    for detector in root.findall('./detectors/detector[@readout]'):
        readout = detector.get('readout')
        declared_layers = detector.findall('./layer[@id]')
        if not definitions.get(readout):
            continue
        fields = bit_fields(definitions[readout])
        if not {'system', 'layer'} <= fields.keys():
            continue
        system = int(detector.get('id'), 0)
        name = detector.get('name')
        if (readout, system) in detectors:
            raise ValueError(f'Duplicate detector system {system} for {readout}')
        fields_by_readout[readout] = fields
        detectors[(readout, system)] = name
        layers.update((int(layer.get('id'), 0), name, readout) for layer in declared_layers)
    if not fields_by_readout:
        raise ValueError('Compact XML must declare detector readouts with system and layer CellID fields')
    return fields_by_readout, detectors, layers


def read_root(path, profile, fields_by_readout, detectors, layers):
    import ROOT  # Load the pinned EDM dictionaries before opening podio frames.
    from podio import reading

    def vector(value):
        return float(value.x), float(value.y), float(value.z)

    def transverse(value):
        offset = tuple(x - origin for x, origin in zip(vector(value), profile.origin_mm))
        return math.fsum(x * axis for x, axis in zip(offset, profile.horizontal_axis)), math.fsum(
            x * axis for x, axis in zip(offset, profile.vertical_axis))

    beam, pdgs, multiplicity = [], Counter(), Counter()
    hits = {layer: [] for layer in layers}
    readouts = None
    for frame in reading.get_reader(str(path)).get('events'):
        available = set(frame.getAvailableCollections())
        matched = sorted(available & fields_by_readout.keys())
        if readouts is None:
            readouts = matched
            if not readouts:
                raise ValueError('No ROOT hit collections match the compact XML readout names')
        elif matched != readouts:
            raise ValueError('Matched hit collection names vary between ROOT events')
        n_primaries = 0
        for particle in frame.get('MCParticles'):
            if particle.getGeneratorStatus() != 1:
                continue
            pdgs[int(particle.getPDG())] += 1
            n_primaries += 1
            x, y = transverse(particle.getVertex())
            p = vector(particle.getMomentum())
            magnitude = math.hypot(*p)
            if not magnitude > 0:
                raise ValueError('Encountered a primary with undefined momentum direction')
            along = math.fsum(a * b for a, b in zip(p, profile.forward_axis))
            px = math.fsum(a * b for a, b in zip(p, profile.horizontal_axis))
            py = math.fsum(a * b for a, b in zip(p, profile.vertical_axis))
            beam.append((x, y, 1000 * math.atan2(px, along), 1000 * math.atan2(py, along), magnitude))
        multiplicity[n_primaries] += 1
        for readout in readouts:
            fields = fields_by_readout[readout]
            for hit in frame.get(readout):
                cell = int(hit.getCellID())
                system = decode(cell, fields['system'])
                layer = decode(cell, fields['layer'])
                detector = detectors.get((readout, system))
                if detector is None:
                    raise ValueError(f'CellID system {system} is absent from the {readout} compact XML')
                hits.setdefault((layer, detector, readout), []).append(
                    (*transverse(hit.getPosition()), float(hit.getTime())))
    if not beam:
        raise ValueError('ROOT events contain no status-1 MCParticles')
    beam = np.asarray(beam)
    hits = {key: np.asarray(rows).reshape(-1, 3) for key, rows in sorted(hits.items())
            if key[2] in readouts}
    if not np.isfinite(beam).all() or any(not np.isfinite(rows).all() for rows in hits.values()):
        raise ValueError('ROOT contains non-finite primary coordinates or hit data')
    return beam, hits, pdgs, multiplicity, readouts


def stats(values):
    if not len(values):
        return {'count': 0}
    return {'count': len(values), 'mean': float(np.mean(values)),
            'sample_sigma': float(np.std(values, ddof=1)) if len(values) > 1 else None,
            'median': float(np.median(values)), 'min': float(np.min(values)), 'max': float(np.max(values))}


def constant(values):
    return np.ptp(values) <= 16 * np.spacing(max(1., float(np.max(np.abs(values)))))


def plot_range(values):
    if not len(values):
        return -1., 1.
    lower, upper = float(np.min(values)), float(np.max(values))
    margin = max(.01, .05 * abs(lower)) if constant(values) else .04 * (upper - lower)
    return lower - margin, upper + margin


def phase_correlations(beam):
    active = [not constant(column) for column in beam[:, :4].T]
    return [[float(np.corrcoef(beam[:, i], beam[:, j])[0, 1]) if active[i] and active[j] else None
             for j in range(4)] for i in range(4)]


def plot_histogram(axis, values, label):
    limits = plot_range(values)
    if constant(values):
        value = float(np.mean(values))
        axis.vlines(value, 0., len(values), linewidth=2.3, color=BLUE)
        axis.annotate(f'Fixed at {value:.5g}', (.97, .95), xycoords='axes fraction',
                      ha='right', va='top', color=INK)
        axis.set_ylim(0., 1.15 * len(values))
    else:
        axis.hist(values, bins=45, range=limits, color=BLUE, alpha=.88, linewidth=0)
        sigma = np.std(values, ddof=1)
        axis.annotate(f'Mean {np.mean(values):.4g}\nSample σ {sigma:.4g}', (.97, .95),
                      xycoords='axes fraction', ha='right', va='top', color=INK,
                      bbox={'facecolor': 'white', 'alpha': .9, 'edgecolor': 'none'})
    axis.set(xlabel=label, xlim=limits, ylabel='Primaries')


def beam_plots(plt, beam, title):
    fig, axes = plt.subplots(2, 3, figsize=(13.2, 7.4), layout='constrained')
    fig.suptitle(f'{title} · Primary beam at generation  |  {len(beam):,} particles', fontsize=17)
    for axis, index in zip((axes[0, 0], axes[0, 1], *axes[1]), (0, 1, 4, 2, 3)):
        plot_histogram(axis, beam[:, index], AXIS_LABELS[index])
    axis = axes[0, 2]
    image = axis.hist2d(beam[:, 0], beam[:, 1], bins=40, cmin=1, cmap='viridis',
                        range=[plot_range(beam[:, 0]), plot_range(beam[:, 1])])[-1]
    fig.colorbar(image, ax=axis, label='Primaries / bin')
    axis.set(xlabel=AXIS_LABELS[0], ylabel=AXIS_LABELS[1])
    return fig


def correlation_plots(plt, beam, observed, profile, title):
    fig, axes = plt.subplots(2, 2, figsize=(10., 7.4), layout='constrained')
    fig.suptitle(f'{title} · Position–angle correlations', fontsize=17)
    for (i, j), axis in zip(((0, 2), (1, 2), (0, 3), (1, 3)), axes.flat):
        axis.scatter(beam[:, i], beam[:, j], s=7, alpha=.26, color=BLUE, linewidths=0,
                     rasterized=True)
        rho = observed[i][j]
        detail = 'Undefined · fixed coordinate' if rho is None else f'Pearson ρ = {rho:+.3f}'
        axis.set_title(f'{detail}   |   configured ρ = {profile.correlation[i][j]:+.2f}')
        axis.set(xlabel=AXIS_LABELS[i], ylabel=AXIS_LABELS[j],
                 xlim=plot_range(beam[:, i]), ylim=plot_range(beam[:, j]))
    return fig


def layer_figure(plt, count, title):
    if count == 0:
        fig, axis = plt.subplots(figsize=(8, 3), layout='constrained')
        fig.suptitle(title, fontsize=17)
        axis.text(.5, .5, 'No hit layers in the matched ROOT collections', ha='center', va='center')
        axis.set_axis_off()
        return fig, []
    columns = min(4, count)
    rows = math.ceil(count / columns)
    fig, axes = plt.subplots(rows, columns, squeeze=False, figsize=(3.55 * columns, 3.2 * rows),
                             layout='constrained')
    for axis in list(axes.flat)[count:]:
        axis.set_axis_off()
    fig.suptitle(title, fontsize=17)
    return fig, list(axes.flat)[:count]


def hit_maps(plt, hits, title):
    from matplotlib.colors import LogNorm

    fig, axes = layer_figure(plt, len(hits), f'{title} · SimTrackerHit maps')
    if not axes:
        return fig
    positions = np.concatenate([rows[:, :2] for rows in hits.values()])
    ranges = [plot_range(positions[:, i]) for i in range(2)]
    histograms = [np.histogram2d(rows[:, 0], rows[:, 1], bins=45, range=ranges)
                  for rows in hits.values()]
    norm = LogNorm(vmin=1, vmax=max(2, max(np.max(counts) for counts, _, _ in histograms)))
    for axis, ((layer, detector, _), rows), (counts, x_bins, y_bins) in zip(axes, hits.items(), histograms):
        image = axis.pcolormesh(x_bins, y_bins, np.ma.masked_equal(counts.T, 0), norm=norm,
                                cmap='viridis', rasterized=True)
        axis.set(title=f'L{layer} · {detector}   ({len(rows):,} hits)',
                 xlabel=AXIS_LABELS[0], ylabel=AXIS_LABELS[1], aspect='equal')
    fig.colorbar(image, ax=axes, label='Hits / bin', shrink=.87)
    return fig


def hit_times(plt, hits, title):
    fig, axes = layer_figure(plt, len(hits), f'{title} · SimTrackerHit times')
    for axis, ((layer, detector, _), rows) in zip(axes, hits.items()):
        times = rows[:, 2]
        if len(times):
            median = float(np.median(times))
            axis.hist(times, bins=48, range=plot_range(times), color=BLUE, log=True)
            axis.axvline(median, color=ACCENT, linestyle='--', linewidth=1.4)
            axis.annotate(f'Median {median:.5g} ns', (.97, .95), xycoords='axes fraction',
                          ha='right', va='top', color=INK,
                          bbox={'facecolor': 'white', 'alpha': .9, 'edgecolor': 'none'})
        axis.set(title=f'L{layer} · {detector}   ({len(rows):,} hits)',
                 xlabel='Hit time [ns]', ylabel='Hits / bin')
    return fig


def render(args):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.backends.backend_pdf import PdfPages

    profile = load_beam_profile(args.beam_profile)
    fields, detectors, layers = readout_layers(args.geometry)
    beam, hits, pdgs, multiplicity, readouts = read_root(args.input, profile, fields, detectors, layers)
    observed = phase_correlations(beam)
    args.output_dir.mkdir(parents=True)
    plt.rcParams.update({'text.color': INK, 'axes.labelcolor': INK, 'axes.titlecolor': INK,
                         'axes.edgecolor': '#748693', 'font.size': 10, 'axes.titlepad': 8})
    with PdfPages(args.output_dir / 'beam_transport.pdf') as pdf:
        figures = (
            ('beam_profiles.png', beam_plots, (beam, args.title)),
            ('position_angle_correlations.png', correlation_plots, (beam, observed, profile, args.title)),
            ('hit_maps.png', hit_maps, (hits, args.title)),
            ('hit_times.png', hit_times, (hits, args.title)),
        )
        for filename, make_figure, inputs in figures:
            figure = make_figure(plt, *inputs)
            figure.savefig(args.output_dir / filename, dpi=150)
            pdf.savefig(figure)
            plt.close(figure)

    def identity(path):
        return {'path': str(path.resolve()), 'sha256': digest(path)}

    write_json(args.output_dir / 'metrics.json', {
        'title': args.title,
        'input': identity(args.input), 'geometry': identity(args.geometry),
        'beam_profile': identity(args.beam_profile), 'events': sum(multiplicity.values()),
        'primaries': len(beam), 'events_by_primary_count': dict(multiplicity), 'pdg_counts': dict(pdgs),
        'hit_collections': {'matched': readouts, 'missing_from_root': sorted(fields.keys() - set(readouts))},
        'basis_global': {'origin_mm': profile.origin_mm, 'forward': profile.forward_axis,
                         'beam_x': profile.horizontal_axis, 'beam_y': profile.vertical_axis},
        'beam': {key: stats(values) for key, values in zip(BEAM_KEYS, beam.T)},
        'correlation_order': PHASE_KEYS, 'observed_correlation': observed,
        'configured_correlation': profile.correlation,
        'layers': [{'layer': layer, 'detector': detector, 'collection': name,
                    'hit_time_ns': stats(rows[:, 2])} for (layer, detector, name), rows in hits.items()],
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', required=True, type=Path, help='EDM4hep events ROOT file')
    parser.add_argument('--beam-profile', required=True, type=Path, help='JSON specifying the beam basis')
    parser.add_argument('--geometry', required=True, type=Path,
                        help='Simulation compact XML with inline detector and hit readout definitions')
    parser.add_argument('--output-dir', required=True, type=Path, help='New child directory under result/')
    parser.add_argument('--title', default='Beam transport QA', help='Title printed on the plots')
    args = parser.parse_args()
    args.output_dir = args.output_dir.resolve()
    if args.output_dir == REPO / 'result' or not args.output_dir.is_relative_to(REPO / 'result'):
        parser.error('--output-dir must be a new child directory of result/')
    try:
        render(args)
    except (OSError, ValueError, KeyError, RuntimeError, ET.ParseError) as error:
        parser.exit(1, f'{error}\n')
    print(f'Saved beam transport QA to {args.output_dir}')


if __name__ == '__main__':
    main()

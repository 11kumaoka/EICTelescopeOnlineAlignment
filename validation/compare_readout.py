"""Report readout equality separately from RecHit occupancy and correlations."""
import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.colors import LogNorm
from matplotlib.patches import Rectangle
import numpy as np

from geometry.mosaix import Geometry, decode
from mosaixReplayer.mxcr_measured import read_profile
from validation.check_measured_mxtf import N, WIDTH


def distributions(directory, active):
    # RawHit CellIDs are also RecHit CellIDs, verified by MosaixParentAudit.
    # The display grid follows the module axes (-Global Y, -Global Z).
    geometry = Geometry()
    axes = {(layer, tile): geometry.tile_pose(layer, tile).rotation
            for layer in active for tile in range(12)}
    by_tf = np.zeros((N, len(active)), dtype=int)
    by_window = np.zeros((len(active), 12), dtype=int)
    by_tile = np.zeros_like(by_window)
    maps = np.zeros((len(active), 888, 936), dtype=int)
    with (directory / 'receiver/events.jsonl').open() as rows:
        for line in rows:
            event = json.loads(line)
            for cell, _, stamp in event[4]:
                plane, tile, col, row = decode(cell)
                i = active.index(plane)
                by_tf[event[0], i] += 1
                by_window[i, stamp // WIDTH] += 1
                by_tile[i, tile] += 1
                rotation = axes[plane, tile]
                if rotation[1][0] > 0:
                    col = 155 - col
                if rotation[2][1] > 0:
                    row = 443 - row
                maps[i, 444*(tile//6)+row, 156*(tile%6)+col] += 1
    summary = json.loads((directory / 'receiver/summary.json').read_text())
    if int(by_tf.sum()) != summary['rec_hits'] or summary['timeslices'] != N:
        raise ValueError('RecHit balance')
    np.savez_compressed(directory / 'distributions.npz', layers=active, hit_maps=maps,
                        tf=by_tf, tile=by_tile, window=by_window)
    total = by_tf.sum(axis=1)
    metrics = dict(tile=by_tile.tolist(), window=by_window.tolist(),
                   hits=int(total.sum()), empty_tf=int((total == 0).sum()),
                   quantiles=np.percentile(total, [0, 50, 95, 100]).tolist(),
                   mean=float(total.mean()), std=float(total.std()),
                   correlation=np.corrcoef(by_tf.T).round(4).tolist(),
                   occupied_pixels=np.count_nonzero(maps, axis=(1, 2)).tolist(),
                   peak=maps.max(axis=(1, 2)).tolist())
    return metrics, maps, total


def compare(root):
    runs = [root / 'measured', root / 'generated']
    inputs = [json.loads((r / 'builder.json').read_text()) for r in runs]
    active = inputs[0]['active_layers']
    if inputs[1]['active_layers'] != active:
        raise ValueError('Plane mismatch')
    controls = [json.loads((r / 'controls.json').read_text()) for r in runs]
    for i in active:
        for key in ('trigger', 'heartbeat', 'status'):
            if controls[0][str(i)][key] != controls[1][str(i)][key]:
                raise ValueError(('control timing or slot', i, key))
    for a, b in zip(*(v['layers'] for v in inputs), strict=True):
        for field in ('data', 'assigned', 'excluded', 'published', 'status', 'trigger', 'heartbeat'):
            if a['stats'][field] != b['stats'][field]:
                raise ValueError((a['layer'], field))
    results = [distributions(r, active) for r in runs]
    labels = ['Measured', 'Simulation']
    report = {label: metrics for label, (metrics, _, _) in zip(labels, results)}
    (root / 'comparison.json').write_text(json.dumps(report, indent=2) + '\n')
    colors = ['#245891', '#bd5026']
    fig, axes = plt.subplots(len(active), 2, figsize=(10, 2.3*len(active)), layout='constrained')
    # Sum non-overlapping 6 x 6 pixel bins. Tile dimensions are multiples of six.
    grids = [m.reshape(len(active), 148, 6, 156, 6).sum(axis=(2, 4)) for _, m, _ in results]
    scale = LogNorm(vmin=1, vmax=max(x.max() for x in grids))
    enabled = {s['layer']: s['gtas'] for s in read_profile()['layers']}
    for j, grid in enumerate(grids):
        axes[0, j].set_title(labels[j])
        for i, plane in enumerate(active):
            ax = axes[i, j]
            ax.set_facecolor('#edf1f5')
            image = ax.imshow(grid[i], norm=scale, origin='lower', interpolation='nearest',
                              cmap='inferno', aspect='auto', extent=(0, 936, 0, 888))
            for tile in set(range(12)) - set(enabled[plane]):
                ax.add_patch(Rectangle((156*(tile % 6), 444*(tile // 6)), 156, 444,
                                       facecolor='#d9dfe4', edgecolor='#8996a0', hatch='///'))
            if grid[i].max() > 100:
                y, x = np.unravel_index(grid[i].argmax(), grid[i].shape)
                ax.scatter(x*6+3, y*6+3, facecolors='none', edgecolors='#0086ae', s=90)
            ax.set_xticks(np.arange(6)*156 + 78, [f'{k} / {k+6}' for k in range(6)])
            ax.set_yticks([0, 444, 888])
            if j == 0:
                ax.set_ylabel(f'Plane {plane}\nPixel row')
            for x in range(156, 936, 156):
                ax.axvline(x, lw=.5, color='gray')
            ax.axhline(444, lw=.5, color='gray')
    fig.colorbar(image, ax=axes, label='Hits per 6 × 6 pixels')
    fig.supxlabel('GTA (lower / upper) · hatched = inactive · circle = peak bin above 100 hits')
    fig.savefig(root / 'maps.png', dpi=160)
    plt.close(fig)
    fig, ax = plt.subplots(2, 2, figsize=(10, 7), layout='constrained')
    for j, (metrics, _, total) in enumerate(results):
        style = dict(label=labels[j], color=colors[j])
        ax[0, 0].stairs(np.bincount(total), **style)
        ax[0, 1].plot(range(12), np.sum(metrics['window'], axis=0), marker='o', **style)
        ax[1, j].imshow(metrics['correlation'], vmin=-1, vmax=1, cmap='RdBu_r')
        ax[1, j].set(xticks=range(len(active)), xticklabels=active,
                     yticks=range(len(active)), yticklabels=active,
                     title=f'{labels[j]} · Pearson r by plane')
        for y, row in enumerate(metrics['correlation']):
            for x, v in enumerate(row):
                ax[1, j].text(x, y, f'{v:.2f}', ha='center', va='center',
                              color='white' if abs(v) > .6 else 'black')
    ax[0, 0].set(xlabel='Hits per TF', ylabel='TF count', yscale='log')
    ax[0, 1].set(xlabel='Window within TF', ylabel='Hits', xticks=range(12))
    for axis in ax[0]:
        axis.legend(frameon=False)
    fig.savefig(root / 'timing.png', dpi=160)
    plt.close(fig)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    compare(parser.parse_args().root)

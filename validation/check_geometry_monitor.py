"""Cross-check web geometry against published shifts and all tile frames in Y/Z(/Rx) runs."""
import argparse
import json
import math
from pathlib import Path

from geometry.transforms import rotation_exp, multiply
from visualization.mosaix.geometry_monitor import history


def read(path):
    return json.loads(path.read_bytes())


def check(root):
    updates = history(root)['updates']
    versions = {row['version']: row for row in updates}
    states = {v: read(root/f'mailbox/v{v}.json') for v in versions}
    surfaces = {}
    for v in versions:
        snapshot = read(root/f'mille/v{v}.surfaces.json')
        assert snapshot['snapshot_sha256'] == states[v]['snapshot_sha256']
        surfaces[v] = {(p['layer'], p['tile']): p for p in snapshot['positions']}
        assert len(surfaces[v]) == 72
    worst = dict(um=0., mrad=0., tile_mm=0., matrix=0.)
    for v, row in versions.items():
        state = states[v]
        assert row['sequence'] == state['first_sequence']
        assert row['batch_id'] == state.get('fit_id')
        if row['restore'] is not None:
            assert row['restore_match'] is True and row['restore'] == state['restore_version']
            assert surfaces[v] == surfaces[row['restore']]
            assert row['cumulative'] == versions[row['restore']]['cumulative']
        if not v:
            assert row['applied'] == [None]*6
        for layer in range(6):
            k = str(layer)
            for kind, base in [('cumulative', 0), ('applied', row['parent'])]:
                if base is None:
                    continue
                actual = row[kind][layer]
                assert actual is not None
                # Independent references: published centre translations and ordered
                # global increments in the mailbox, never the Fit suggestions.
                shift = [a-b for a,b in zip(state['cumulative_mm'][k], states[base]['cumulative_mm'][k])]
                if kind == 'applied' and k in state.get('increment_mm', {}):
                    assert math.dist(shift, state['increment_mm'][k]) < 1e-12
                worst['um'] = max(worst['um'], math.dist(actual[:3], [1000*x for x in shift]))

                def orientation(s):
                    c, t = 1., 0.
                    for step in s.get('rotation_history_rad', []):
                        x, y, z = step.get(k, [0.]*3)
                        assert y == z == 0
                        c, t = c*math.cos(x)-t*math.sin(x), t*math.cos(x)+c*math.sin(x)
                    return c, t

                c, t = orientation(state)
                c0, t0 = orientation(states[base])
                rx = math.atan2(t*c0-c*t0, c*c0+t*t0)
                worst['mrad'] = max(worst['mrad'], math.dist(actual[3:], [rx*1000, 0., 0.]))
                # Reconstruct every tile with the reported motion about the old pivot.
                old = [surfaces[base][layer, i] for i in range(12)]
                center = [sum(axis)/12 for axis in zip(*(p['center_mm'] for p in old))]
                q = rotation_exp([x/1000 for x in actual[3:]])
                for i, tile in enumerate(old):
                    target = surfaces[v][layer,i]
                    arm = [x-y for x,y in zip(tile['center_mm'], center)]
                    predicted = [center[j] + actual[j]/1000 + sum(x*y for x,y in zip(arm,q[j])) for j in range(3)]
                    worst['tile_mm'] = max(worst['tile_mm'], math.dist(predicted,target['center_mm']))
                    basis = multiply(q, tile['transform'])
                    worst['matrix'] = max(worst['matrix'], max(abs(basis[a][b]-target['transform'][a][b])
                                                            for a in range(3) for b in range(3)))
    assert worst['um'] < 1e-8 and worst['mrad'] < 1e-9 and worst['tile_mm'] < 1e-10 and worst['matrix'] < 1e-12
    print(root, len(updates)*72, 'tile poses', worst)
    return updates


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runs', type=Path, nargs='+')
    for directory in parser.parse_args().runs:
        check(directory)

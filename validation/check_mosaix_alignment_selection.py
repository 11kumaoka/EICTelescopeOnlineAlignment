"""Compare the pre-selection plugin and the new plugin on four tile0 pencil shots."""

import argparse
from collections import Counter
import json
import os
from pathlib import Path

from geometry.mosaix import Geometry
from geometry.mosaix.cellid import decode
from validation.check_direct_mxcr import run
from validation.check_mosaix_children import write_fixture


def records(path):
    return sorted(map(json.loads, path.read_text().splitlines()),
                  key=lambda row: (row['tfID'], row['eventID']))


def replay(root, build, plugin, workers, label):
    out = root / f'{label}-{workers}'
    env = {'LD_LIBRARY_PATH': f'{build}:{os.getenv("LD_LIBRARY_PATH", "")}',
           'JANA_PLUGIN_PATH': f'{plugin}:{build}:{os.getenv("JANA_PLUGIN_PATH", "")}'}
    run(root / 'export', out, build, threads=workers, audit_parent=False,
        extra_plugins=['dd4hep', 'evaluator', 'acts', 'algorithms_init', 'beam',
                       'MosaixSplitting', 'MosaixChildAudit', 'MosaixTracking'],
        extra_parameters=[f'-Pdd4hep:xml_files={root}/geometry.xml', '-Pacts:MaterialMap=',
                          '-Pmosaix_seed_tracks=1', '-Pmosaix_child_audit:check_seeds=1',
                          f'-Pmosaix_child_audit:output={out}/children.jsonl',
                          f'-Pmosaix_tracking_audit:output={out}/tracks.jsonl'],
        eicrecon_env=env)
    return records(out / 'tracks.jsonl'), records(out / 'children.jsonl')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build', type=Path, required=True)
    parser.add_argument('--baseline', type=Path, required=True, help='Directory with old MosaixTracking.so')
    parser.add_argument('--digitization', type=Path, required=True, help='tile0 digitization_qa.json')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    root = args.output.resolve()
    root.mkdir()
    Geometry().write_xml(root / 'geometry.xml', acts_metadata=True)
    events = json.loads(args.digitization.read_text())['events']
    if len(events) != 4:
        raise ValueError('Expected four simulated events')
    cells = [sorted(hit['cell_id'] for hit in event['hits']) for event in events]
    for event in cells:
        if sorted(decode(cell)[:2] for cell in event) != [(i, 0) for i in range(6)]:
            raise ValueError('Expected one hit per layer on tile0')
    # Add a five-plane copy of the first shot. TF 5 closes the final data TF.
    cells.insert(0, [cell for cell in cells[0] if decode(cell)[0] != 5])

    def pixels(tf, layer):
        if tf == len(cells):
            return []
        return [decode(cell)[2:] for cell in cells[tf] if decode(cell)[0] == layer]

    write_fixture(root / 'export', pixel_source=pixels)
    reference = None
    for workers in (1, 4):
        before, _ = replay(root, args.build.resolve(), args.baseline.resolve(), workers, 'before')
        after, children = replay(root, args.build.resolve(), args.build.resolve(), workers, 'after')
        if reference is not None and after != reference:
            raise ValueError('Tracking or selection differs between workers')
        reference = after
        if [row['tfID'] for row in after] != list(range(len(cells))):
            raise ValueError('Missing or extra PhysicsEvent')
        counts = Counter()
        for old, new, child, expected in zip(before, after, children, cells, strict=True):
            if sorted(hit['cellID'] for hit in child['recHits']) != expected:
                raise ValueError('Digitized pixel addresses changed in replay')
            ordinary = {k: v for k, v in new.items() if k not in ('alignmentTracks', 'alignmentDecisions')}
            if ordinary != old:
                raise ValueError(f'Ordinary tracking changed: {old} vs {ordinary}')
            resolved = new['resolvedTracks']
            if len(resolved) != 1 or resolved[0]['measurements'] != len(expected):
                raise ValueError(f'Unexpected resolved track: {new}')
            full = len(expected) == 6
            if (new['alignmentDecisions'] != ['accepted' if full else 'measurementCount']
                    or new['alignmentTracks'] != (resolved if full else [])):
                raise ValueError(f'Incorrect selection or copied ACTS states: {new}')
            counts.update(new['alignmentDecisions'])
        print(f'{workers} workers: {counts.total()} resolved, {dict(counts)}, ordinary tracking unchanged')


if __name__ == '__main__':
    main()

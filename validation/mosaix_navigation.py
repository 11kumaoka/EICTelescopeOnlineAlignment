"""Check navigation using physical overlap rays, independent of the displaced-data replay."""
import argparse
import json
from pathlib import Path

import numpy as np

from calibration.alignment.mosaix import geometry
from calibration.alignment.mosaix_approval import read
from calibration.reconstruction.mosaix import reconstruct
from geometry.mosaix import COLUMNS, ROWS, encode
from research_common import write_json
from validation.check_mosaix_closure import frame
from validation.check_mosaix_displacements import layout
from validation.check_mosaix_rotations import check_surfaces


def probes(config):
    geo = geometry(config)
    size = np.array(geo.tile_size_mm)[0:2]
    # Each positive-area common active rectangle gets an interior ray.
    for fixed in range(12):
        for moving in range(12):
            first, second = [np.array(geo.tile_pose(i, t).translation) for i, t in [(0, fixed), (2, moving)]]
            if np.any(size-abs(first[1:]-second[1:]) < .1):
                continue
            cells = []
            for layer in range(6):
                tile = moving if layer == 2 else fixed
                pose = geo.tile_pose(layer, tile)
                point = (first+second)/2
                point[0] = pose.translation[0]
                xy = np.array(pose.inverse().apply(point))[:2]
                pixel = np.rint(xy/config['pixel_pitch_mm'] + [(COLUMNS-1)/2, (ROWS-1)/2])
                cells.append(encode(layer, tile, *map(int, pixel)))
            yield cells


def run(root, axis, um):
    config, _ = layout(axis, um)
    root.mkdir(parents=True)
    geometry(config).write_xml(root/'reconstruction.xml', acts_metadata=True)
    rays = list(probes(config))
    assert rays
    stream = root/'rays.jsonl'
    with stream.open('w') as out:
        for i, cells in enumerate(rays):
            print(json.dumps(frame(i, [dict(cell_id=c) for c in cells])), file=out)
        print('EOS', len(rays), file=out)
    reconstruct(Path('build/step1').resolve(), Path('result/libalgorithms_tracking.so').resolve(),
                root, stream, len(rays), 15, extra=['-PMosaixMille:versioned=1', '-PMosaixMille:diagnostics=1'])
    check_surfaces(root/'mille', 0, config)
    matches = set()
    for row in (root/'mille/events.jsonl').read_text().splitlines():
        event = json.loads(row)
        for t in event['tracks']:
            assert [eq['cell'] for eq in t['equations']] == rays[event['tf']]
            matches.add(event['tf'])
    result = dict(expected=len(rays), accepted=len(matches), missed=sorted(set(range(len(rays)))-matches))
    write_json(root/'navigation.json', result)
    print(root.name, result, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    for axis in 'YZ':
        for um in (5000, 10000):
            run(args.output.resolve()/f'{axis}{um}', axis, um)

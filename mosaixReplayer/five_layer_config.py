"""Create five-active-plane copies of existing MXTF receiver/replayer settings."""
import argparse
import json
from pathlib import Path

ACTIVE = list(range(5))
SWAP_01 = {0: 1, 1: 0, 2: 2, 3: 3, 4: 4}


def select_rows(config, key):
    rows = config[key]
    ids = [r['layer'] for r in rows]
    if (any(type(i) is not int or not 0 <= i < 6 for i in ids)
            or len(set(ids)) != len(ids) or not set(ACTIVE).issubset(ids)):
        raise ValueError(f'{key}: need distinct physical layers 0 through 4')
    by_layer = {r['layer']: r for r in rows}
    return [dict(by_layer[i]) for i in ACTIVE]


def make(input_path, output, send_path=None, *, swap_planes_0_1=False):
    inputs = json.loads(input_path.read_text())
    if 'plane_to_layer' in inputs or any('source_plane' in r for r in inputs['layers']):
        raise ValueError('Use the original unmapped receiver configuration; do not apply mapping twice')
    inputs['layers'] = select_rows(inputs, 'layers')
    inputs['active_layers'] = ACTIVE
    sends = None
    if send_path is not None:
        sends = json.loads(send_path.read_text())
        sends['sources'] = select_rows(sends, 'sources')
        for src, receiver in zip(sends['sources'], inputs['layers']):
            if src['endpoint'] != receiver['endpoint'] or src['method'] != 'connect':
                raise ValueError('Replayer endpoint/method does not match builder input')
            # Resolve relative to the original manifest, not the new manifest.
            for field in ('file', 'index'):
                if field in src:
                    src[field] = str((send_path.parent / src[field]).resolve())
    if swap_planes_0_1:
        # Keep each physical input's endpoint, GTA permutation, readout mode and
        # any timing options together. Only its logical layer assignment changes.
        # Keep Replayer sources in physical-ID order: they send intact MXCR bytes.
        for row in inputs['layers']:
            physical = row['layer']
            row['source_plane'] = physical
            row['layer'] = SWAP_01[physical]
        inputs['layers'].sort(key=lambda row: row['layer'])
        inputs['plane_to_layer'] = {str(plane): layer for plane, layer in SWAP_01.items()}
    output.mkdir(parents=True, exist_ok=False)
    (output / 'input.json').write_text(json.dumps(inputs, indent=2) + '\n')
    if sends is not None:
        (output / 'send.json').write_text(json.dumps(sends, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input-config', type=Path, required=True)
    parser.add_argument('--send-config', type=Path)
    parser.add_argument('--swap-planes-0-1', action='store_true',
                        help='Map hardware Plane 00 to Layer 1 and Plane 01 to Layer 0')
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args()
    make(args.input_config, args.output_dir, args.send_config, swap_planes_0_1=args.swap_planes_0_1)

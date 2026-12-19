"""Create five-active-plane copies of existing MXTF receiver/replayer settings."""
import argparse
import json
from pathlib import Path

ACTIVE = list(range(5))


def select_rows(config, key):
    rows = config[key]
    ids = [r['layer'] for r in rows]
    if (any(type(i) is not int or not 0 <= i < 6 for i in ids)
            or len(set(ids)) != len(ids) or not set(ACTIVE).issubset(ids)):
        raise ValueError(f'{key}: need distinct physical layers 0 through 4')
    by_layer = {r['layer']: r for r in rows}
    return [dict(by_layer[i]) for i in ACTIVE]


def make(input_path, output, send_path=None):
    inputs = json.loads(input_path.read_text())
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
    output.mkdir(parents=True, exist_ok=False)
    (output / 'input.json').write_text(json.dumps(inputs, indent=2) + '\n')
    if sends is not None:
        (output / 'send.json').write_text(json.dumps(sends, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input-config', type=Path, required=True)
    parser.add_argument('--send-config', type=Path)
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args()
    make(args.input_config, args.output_dir, args.send_config)

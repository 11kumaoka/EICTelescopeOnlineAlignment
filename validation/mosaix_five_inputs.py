"""Project the frozen six-sensor Geant4 references onto the five readout planes."""
import argparse
import json
from pathlib import Path

from calibration.alignment.mosaix import geometry, settings
from calibration.alignment.mosaix_lifecycle import verify_pool
from research_common import digest, write_json


def project(src, dst, active):
    mask = sum(1 << i for i in active)
    with src.open() as source, dst.open('x') as out:
        for index, line in enumerate(source):
            if line.strip() == f'EOS {index}' and not source.read().strip():
                print(line.strip(), file=out)
                return
            row = json.loads(line)
            if 'frame' in row:
                # The independent sample has one nominal window per generated primary.
                frame = row['frame']
                if frame['index'] != index or len(frame['layers']) != 6:
                    raise ValueError('Invalid holdout frame')
                hits = []
                for layer in active:
                    for w in frame['layers'][f'layer{layer}']['windows']:
                        if w['absolute_window'] != index or w['late_hits']:
                            raise ValueError('Expected single-window simulation')
                        hits.extend([layer, h['tile'], h['pixel_x'], h['pixel_z'], 0] for h in w['hits'])
            else:
                if row['timeframe_id'] != index or row.get('active_layer_mask', 63) != 63:
                    raise ValueError('Invalid training frame')
                hits = [h for h in row['hits'] if h[0] in active]
            print(json.dumps(dict(timeframe_id=index, active_layer_mask=mask, hits=hits, run=row['run'])), file=out)
    raise ValueError('Missing EOS')


def prepare(root, out):
    cfg = settings(Path('calibration/alignment/config/mosaix_five_yz.json'))
    src = root/'inputs'
    out.mkdir()
    base = json.loads((src/'base.json').read_text())
    # Inject only target offsets. Both references and the installed L5 remain nominal.
    for update in base['updates']:
        for layer in list(update):
            if int(layer) not in cfg['target_layers']:
                del update[layer]
    write_json(out/'base.json', base)
    geometry(base).write_xml(out/'startup.xml', acts_metadata=True)
    project(src/'training.jsonl', out/'training.jsonl', cfg['active_layers'])
    pool = json.loads((src/'samples.json').read_text())
    for sample in pool:
        path = Path(sample['path'])
        if digest(path) != sample['sha256']:
            raise ValueError('Changed simulation sample')
        dest = out/path.name
        project(path, dest, cfg['active_layers'])
        sample.update(path=str(dest), sha256=digest(dest))
    verify_pool(out/'training.jsonl', pool)
    write_json(out/'samples.json', pool)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    prepare(args.root.resolve(), args.output.resolve())

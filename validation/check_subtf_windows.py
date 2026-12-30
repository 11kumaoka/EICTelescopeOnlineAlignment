"""Exercise both MXTF builders with EICrecon monitoring and check each published interval."""
import argparse
from itertools import zip_longest
import json
from pathlib import Path

from geometry.mosaix import Geometry
from validation import check_direct_mxtf as direct, check_hit_mxtf as hit


def check(directory):
    root = directory / 'builder'
    total = empty = zero = 0
    with (root/'parents.jsonl').open() as parents, (root/'subtf-windows.jsonl').open() as windows, \
            (root/'acquisition.jsonl').open() as origins:
        for index, (raw, line, origin) in enumerate(zip_longest(parents, windows, origins)):
            frame = json.loads(raw)['frame']
            row = json.loads(line)
            assert row['timeframe_id'] == frame['index'] == index
            if 'coverage' in frame:
                bounds = {c['layer']: (c['begin'], c['end']) for c in frame['coverage']}
                empty += not frame['records']
                assert row['sync']['partial'] == frame['partial']
            else:
                bounds = {int(k[5:]): (c['window_begin'], c['window_end']) for k, c in frame['layers'].items()}
                empty += not any(w['hits'] or w['late_hits'] for c in frame['layers'].values() for w in c['windows'])
                assert row['sync']['trigger_ids'] == frame['trigger_ids']
            timing = json.loads(origin)
            if 'coverage' in frame:
                if index == 0:
                    first = frame['begin']
                offset = frame['begin'] - first
                end = max((b for a, b in bounds.values() if b > a), default=frame['begin']) - first
            else:
                offset = min(v['window_begin'] - v['first_trigger_window'] for v in frame['layers'].values())
                end = min(v['window_end'] - v['first_trigger_window'] for v in frame['layers'].values())
            assert timing == dict(timeframe_id=index, run_id=row['run_id'], run_number=row['run_number'],
                                  offset=offset, end_offset=end)
            assert [v['layer_id'] for v in row['layers']] == sorted(bounds)
            for layer in row['layers']:
                a, b = bounds[layer['layer_id']]
                assert (layer['window_begin'], layer['window_end'], layer['n_window']) == (a, b, b-a)
                total += 1
                zero += a == b
    assert total and empty
    print(directory, 'layer intervals', total, 'empty TF', empty, 'zero spans', zero, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    build, root = args.build.resolve(), args.output.resolve()
    root.mkdir()
    Geometry().write_xml(root/'geometry.xml', acts_metadata=False)
    plugins = ['dd4hep', 'evaluator', 'acts', 'algorithms_init', 'beam', 'MosaixSplitting', 'MosaixMonitoring']
    for name in ('periodic', 'hit5', 'hit6'):
        out = root/name
        params = [f'-Pdd4hep:xml_files={root}/geometry.xml', '-PMosaixSplitting:reconstructOnly=1',
                  f'-PMosaixMonitoring:acquisitionLog={out}/builder/acquisition.jsonl',
                  '-PMosaixMonitoring:snapshotEnabled=1', f'-PMosaixMonitoring:snapshotDirectory={out}/snapshots',
                  f'-PMosaixMonitoring:output={out}/monitoring.root']
        if name == 'periodic':
            direct.fixture(root/'inputs', 0)
            direct.run(root/'inputs', out, build, mxtf_endpoint='tcp://127.0.0.1:15796',
                       extra_plugins=plugins, extra_parameters=params)
        else:
            out.mkdir()
            hit.fixture(out, tuple(range(int(name[-1]))), 20000, 0)
            hit.run(out, build, 1, receiver_command=[
                'eicrecon', '-Pplugins_to_ignore=default', '-Pnthreads=1',
                '-Pplugins=log,TelescopeStreaming,' + ','.join(plugins), *params,
                '-Ptelescope_zmq_source:run_id=hit', '-Ptelescope_zmq_source:run_number=42',
                f'-Ptelescope_zmq_source:integration_window_ps={hit.WIDTH}',
                f'-Ptelescope_zmq_source:ready_file={out}/ready.json',
                f'-Ptelescope_zmq_source:eos_file={out}/eos.json', 'mosaix-mxtf-ack:tcp://127.0.0.1:*'])
        check(out)
        meta = json.loads((out/'snapshots/latest.json').read_text())
        entries = meta['entries']
        for key in entries:
            if key.startswith('delta_time_'):
                assert entries[key] == entries[key.replace('delta_time_', 'delta_window_')]
        assert meta.get('active_layer_mask', 63) == (31 if name == 'hit5' else 63)
        assert meta['timeframes'] == json.loads((out/'builder/summary.json').read_text())['frames']


if __name__ == '__main__':
    main()

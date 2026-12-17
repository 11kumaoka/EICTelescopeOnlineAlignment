"""Check the 2026-12-17 six-plane capture through MXTF and EICrecon."""
import argparse
from collections import Counter
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess

from mosaixReplayer import mxtf
from mosaixReplayer.mxcr import decode, iter_records, read_header
from mosaixReplayer.mxcr_tf import DirectTFBuilder, Policy

N = 1000
WIDTH = 50_000_000
RUN = 42


def build(source, output):
    output.mkdir()
    with ExitStack() as stack:
        audit = stack.enter_context((output / 'audit.jsonl').open('x'))
        frames = stack.enter_context((output / 'frames.jsonl').open('x'))
        builder = DirectTFBuilder(Policy(wait_ms=0), [range(12)] * 6,
                                  lambda row: print(json.dumps(row), file=audit), run=RUN)
        inputs, tiles = [], []
        for i in range(6):
            stream = stack.enter_context((source / f'plane{i}_20261217_193254.mxcr').open('rb'))
            header = read_header(stream)
            builder.header(i, header)
            tiles.append(sorted(header.configured_tiles))
            inputs.append(iter_records(stream))

        # This capture spans less than one Window16 epoch after Trigger 1.
        # Count directly by modular displacement, independently of anchor resolution.
        starts = []
        prefix = [0] * 6
        expected = [Counter() for _ in inputs]
        actual = [Counter() for _ in inputs]

        def publish(eos=False):
            for parent, _ in builder.ready(0, eos=eos):
                frame = parent['frame']
                index = frame['index']
                if frame['trigger_ids'] != [index + 1, index + 2]:
                    raise ValueError(frame['trigger_ids'])
                for i, counts in enumerate(actual):
                    layer = frame['layers'][f'layer{i}']
                    if layer['issues'] or layer['window_end'] - starts[i] >= 65536:
                        raise ValueError((index, i, layer['issues']))
                    for window in layer['windows']:
                        w = window['relative_window']
                        if window['observed_tiles'] != tiles[i] or window['data_packets'] != len(tiles[i]):
                            raise ValueError(('tile coverage', i, w))
                        counts[w, 'data'] += window['data_packets']
                        counts[w, 'pixels'] += len(window['hits']) + len(window['late_hits'])
                print(json.dumps(mxtf.project(parent, WIDTH)), file=frames)

        for trigger in range(1, N + 2):
            for i, records in enumerate(inputs):
                for record in records:
                    builder.observe(i, record, 0)
                    if record.kind == 2:
                        if record.trigger_id != trigger:
                            raise ValueError((i, trigger, record.trigger_id))
                        if trigger == 1:
                            starts.append(record.local_absolute_window)
                        break
                    if record.kind != 1:
                        continue
                    if trigger == 1:
                        prefix[i] += 1
                        continue
                    w = (record.window16 - starts[i]) % 65536
                    data = decode(record, profile='plane0-20261217', verify_checksum=True)
                    if data['tru_status']:
                        raise ValueError(('TRU status', i, record.offset))
                    expected[i][w, 'data'] += 1
                    expected[i][w, 'pixels'] += len(data['pixels'])
                else:
                    raise EOFError((i, trigger))
            publish()
        builder.finish_inputs()
        publish(eos=True)
        builder.finish()
        if builder.count != N or builder.buffered_packets or expected != actual:
            raise ValueError((builder.count, builder.buffered_packets,
                              [(a-b, b-a) for a, b in zip(expected, actual)]))

        def totals(counts):
            return {key: sum(n for (_, k), n in counts.items() if k == key)
                    for key in ('data', 'pixels')}

        layers = []
        for i, start in enumerate(starts):
            windows = builder.previous[1][i] - start
            if (prefix[i] != builder.stats[f'pre_trigger_data_layer{i}'] or
                    totals(actual[i])['data'] != windows * len(tiles[i])):
                raise ValueError(('incomplete capture', i))
            layers.append(dict(layer=i, excluded=prefix[i], start=start, windows=windows,
                               input=totals(expected[i]), output=totals(actual[i])))
        summary = dict(frames=builder.count, layers=layers, counters=dict(builder.stats))
        (output / 'builder.json').write_text(json.dumps(summary, indent=2) + '\n')
        print(summary)


def receive(directory, binaries, splitting):
    from geometry.mosaix import Geometry, encode
    from validation.check_direct_mxcr import wait_ready

    summary = json.loads((directory / 'builder.json').read_text())
    out = directory / 'receiver'
    out.mkdir()
    Geometry().write_xml(out / 'mosaix.xml', acts_metadata=False)
    env = os.environ | {'JANA_PLUGIN_PATH': f'{binaries}:{splitting}:{os.getenv("JANA_PLUGIN_PATH", "")}'}
    source = '-Ptelescope_zmq_source:'
    command = ['eicrecon', '-Pplugins_to_ignore=default', '-Pnthreads=1',
               '-Pplugins=log,TelescopeStreaming,MosaixParentAudit,dd4hep,evaluator,acts,algorithms_init,beam,MosaixSplitting',
               '-PMosaixSplitting:reconstructOnly=1',
               f'-Pdd4hep:xml_files={out}/mosaix.xml', '-Pmosaix_audit:check_rec_hits=1',
               f'-Pmosaix_audit:output={out}/events.jsonl', source + 'run_id=measured',
               source + f'run_number={RUN}', source + f'integration_window_ps={WIDTH}',
               source + f'ready_file={out}/ready.json', source + f'eos_file={out}/eos.json',
               'mosaix-mxtf-ack:tcp://127.0.0.1:*']
    with (out / 'eicrecon.log').open('x') as log, subprocess.Popen(
            command, env=env, stdout=log, stderr=subprocess.STDOUT) as process:
        try:
            ready = out / 'ready.json'
            wait_ready(ready, process)
            receipt = json.loads(ready.read_text())
            endpoint = receipt['bound_endpoint']
            if mxtf.receiver_width(receipt, endpoint, RUN) != WIDTH:
                raise ValueError(receipt)
            sender = binaries / 'streaming_zeromq/MosaixMxtfSender'
            payload = (directory / 'frames.jsonl').read_bytes() + f'EOS {N}\n'.encode()
            subprocess.run([sender, endpoint, str(RUN)], input=payload, check=True, timeout=180)
            if process.wait(timeout=120):
                raise RuntimeError(f'EICrecon failed, see {log.name}')
        finally:
            if process.poll() is None:
                process.kill()
    eos = json.loads((out / 'eos.json').read_text())
    if (eos['payload_encoding'], eos['stream_id'], eos['eos_sequence'],
            eos['data_messages_emitted']) != ('mxtf-flatbuffers', RUN, N, N):
        raise ValueError(eos)
    raw_count = rec_count = events = 0
    with (directory / 'frames.jsonl').open() as frames, (out / 'events.jsonl').open() as rows:
        for index, (line, row) in enumerate(zip(frames, rows, strict=True)):
            frame, event = json.loads(line), json.loads(row)
            if event[:4] != [index, RUN, 0, 1] or frame['timeframe_id'] != index:
                raise ValueError(('identity', index))
            mask = sum(1 << i for i in summary.get('active_layers', range(6)))
            metadata = json.loads(event[5])
            if (metadata['timeframe_id'] != index or metadata.get('active_layer_mask', 63) != mask
                    or frame.get('active_layer_mask', 63) != mask):
                raise ValueError(('MXTF identity or active layers', index))
            for hit, raw, timing in zip(frame['hits'], event[4], event[6], strict=True):
                layer, tile, col, pixel_row, window = hit
                if (raw != [encode(layer, tile, col, pixel_row), 1, window * WIDTH] or
                        timing != [layer, window, window * WIDTH, 10**12, WIDTH, 10**12]):
                    raise ValueError((index, hit, raw, timing))
            raw_count += len(event[4])
            rec_count += event[7]['rec_hits']
            events += 1
    if events != N or raw_count != rec_count or raw_count != sum(
            layer['input']['pixels'] for layer in summary['layers']):
        raise ValueError((events, raw_count, rec_count))
    result = dict(timeslices=events, raw_hits=raw_count, rec_hits=rec_count)
    (out / 'summary.json').write_text(json.dumps(result) + '\n')
    print(result)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, help='Omit to receive a previously built sample')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--build', type=Path, required=True)
    parser.add_argument('--splitting', type=Path, help='Defaults to --build')
    args = parser.parse_args()
    if args.source:
        build(args.source, args.output)
    receive(args.output.resolve(), args.build.resolve(), (args.splitting or args.build).resolve())

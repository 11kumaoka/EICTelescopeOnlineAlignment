"""Compare actual ETFB and MXTF Timeslices from the same six scheduled MXCR streams."""

import argparse
import json
from pathlib import Path

from geometry.mosaix.cellid import encode
from mosaixReplayer.mxcr import HEARTBEAT_HEADER, TRIGGER_HEADER, read_header
from mosaixReplayer.mxcr_export import data_record, header
from research_common import digest, write_json
from validation.check_direct_mxcr import PROFILE, run

WIDTH = 50_000_000


def fixture(root, tick, post=False, original=None):
    root.mkdir()
    sources = []
    for layer in range(6):
        chip = f'layer{layer}'
        path, index = root / f'{chip}.mxcr', root / f'{chip}.jsonl'
        start = 65529 + layer
        if original:
            # Preserve the file UUID and all header bytes when changing only ticks.
            with (original / path.name).open('rb') as stream:
                data = bytearray(read_header(stream).raw)
        else:
            data = bytearray(header(dict(source=dict(chip_name=chip), acquisition=dict(
                clock_hz=40_000_000, sync_interval_cycles=2000))))

        def trigger(number, offset):
            absolute = start + offset
            data.extend(TRIGGER_HEADER.pack(2, absolute % 65536, number, absolute + 1, tick))

        def packet(offset, seq, column):
            data.extend(data_record(layer, start + offset, seq, [(column, 30 + layer)],
                                    PROFILE, tag_offset=0))

        trigger(1, 0)
        trigger(2, 5 + layer)  # First TF empty. TF 1 starts at relative 5..10.
        packet(7 + layer, 1, 10 + layer)
        if layer == 0:
            packet(7, 2, 10)  # Same pixel in a different packet, after Window16 wrap.
        trigger(3, 15 + layer)
        if layer == 2:
            packet(12, 3, 70)  # Late but still buffered until the next absolute anchor.
        if layer:
            packet(16 + layer, 4, 80)  # Earliest layer has no hits in TF 2.
        trigger(4, 25 + layer)
        data.extend(HEARTBEAT_HEADER.pack(3, 0, 0, start + 30 + layer + 1))
        schedule = [dict(offset=0, length=len(data), scheduled_ps=0)]
        if post and layer == 0:
            offset = len(data)
            packet(7, 5, 90)
            data.extend(HEARTBEAT_HEADER.pack(3, 0, 0, start + 32))
            schedule.append(dict(offset=offset, length=len(data) - offset, scheduled_ps=500_000_000_000))
        path.write_bytes(data)
        index.write_text(''.join(json.dumps(row) + '\n' for row in schedule))
        sources.append(dict(layer=layer, chip=chip, file=path.name, index=index.name,
                            sha256=digest(path), index_sha256=digest(index)))
    write_json(root / 'manifest.json', dict(sources=sources))


def rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def compare(etfb, mxtf):
    # Explicit fixture oracle, independent of the Builder projection and both senders.
    expected = [[], [], []]
    for layer in range(6):
        expected[1].append((layer, 10 + layer, 2 + layer))
        if layer == 0:
            expected[1].append((0, 10, 2))
        if layer == 2:
            expected[1].append((2, 70, 7))
        if layer:
            expected[2].append((layer, 80, 1 + layer))
    parents = rows(mxtf / 'builder/parents.jsonl')
    if not parents[1]['frame']['has_late_data']:
        raise ValueError('Missing accepted late hit')
    for i, (hits, old, new, parent) in enumerate(zip(
            expected, rows(etfb / 'events.jsonl'), rows(mxtf / 'events.jsonl'), parents, strict=True)):
        if old[:4] != new[:4] or new[:4] != [i, 42, 0, 1] or parent['frame']['index'] != i:
            raise ValueError(f'TF identity mismatch at {i}')
        before = json.loads(old[5])['frame']
        if (before['layers'], before['trigger_ids']) != (parent['frame']['layers'], parent['frame']['trigger_ids']):
            raise ValueError(f'Different input assignment or timing at {i}')
        if json.loads(new[5]) != dict(schema='mosaix-common-tf-v1', time_basis='tf_relative_window',
                                      timeframe_id=i, integration_window_ps=WIDTH):
            raise ValueError(f'MXTF metadata mismatch at {i}')
        for (layer, column, window), legacy, raw, timing in zip(hits, old[4], new[4], new[6], strict=True):
            cell = encode(layer, layer, column, 30 + layer)
            # ETFB RawTrackerHit uses layer-local elapsed time. Each layer begins
            # "layer" windows after the common origin in both nonempty TFs.
            if (legacy != [cell, 1, (window - layer) * WIDTH] or raw != [cell, 1, window * WIDTH]
                    or timing != [layer, window, window * WIDTH, 10**12, WIDTH, 10**12]):
                raise ValueError(f'TF {i}, layer {layer}: {legacy}, {raw}, {timing}')
    print(f'{mxtf.name}: 3 TF = 3 JEvents, hits 0/8/5, ETFB and MXTF matched')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--endpoint', default='tcp://127.0.0.1:5569')
    args = parser.parse_args()
    root = args.output
    root.mkdir()
    fixture(root / 'input', 0)
    run(root / 'input', root / 'etfb', args.build)
    for name, tick, post in [('input', 0, False), ('altered', 0xffffffff, False), ('post', 0, True)]:
        if name != 'input':
            fixture(root / name, tick, post, root / 'input')
        target = root / f'mxtf-{name}'
        result = run(root / name, target, args.build, mxtf_endpoint=args.endpoint)
        if result['counters'].get('post_publication_data', 0) != int(post):
            raise ValueError('Unexpected post-publication hit count')
        compare(root / 'etfb', target)


if __name__ == '__main__':
    main()

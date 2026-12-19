"""Compare complete input records with corrected handoff before and after acquisition."""
import argparse
from io import BytesIO
import json
from pathlib import Path

from mosaixReplayer.hit_buffer import HitSynchronizer
from mosaixReplayer.hit_time import CalibrationConfig
from mosaixReplayer.mxcr import HEARTBEAT_HEADER, decode, iter_records
from mosaixReplayer.mxcr_export import data_record, wrapped_record
from validation.check_hit_phase import OFFSETS
from validation.check_hit_time import CASES, HZ, PROFILE, streams


def heartbeat(w):
    return HEARTBEAT_HEADER.pack(3, 0, 0, w+1)


def validate(name, seed, timeout):
    layers = (0, 1, 2, 4) if name == 'four' else tuple(range(6))
    cfg = CalibrationConfig(layers=layers, phase_tolerance=.25, timeout_s=timeout)
    inputs = dict(streams(layers, seed, *CASES[name], offsets=OFFSETS))
    markers = []
    sync = HitSynchronizer(cfg, markers.append)
    received, controls, expected, expected_controls = [], [], [], []
    counts = dict(pixels=0, hot_pixels=0, outside_support=0, after_sync=0, empty=0, status=0)

    def consume(batch):
        if sync.state != 'SYNCHRONIZED' and (batch.observations or batch.controls):
            raise AssertionError('Output before synchronization')
        for row in batch.observations:
            obs = row.observation
            if type(row.window) is not int or row.calibration_id != 1:
                raise AssertionError('Noninteger or stale correction')
            received.append((row.window, obs.layer, obs.record.offset, obs.record.raw))
        controls.extend((i, r.offset, r.raw) for i, r in batch.controls)

    def send(i, raw, offset=0):
        stream = BytesIO(raw)
        stream.seek(offset)
        for r in iter_records(stream):
            if r.kind in (1, 4):
                # Known simulation stamps are below 65536 throughout this run.
                expected.append((r.window16, i, r.offset, r.raw))
                if r.kind == 1:
                    pixels = decode(r, profile='plane0-20261217')['pixels']
                    counts['pixels'] += len(pixels)
                    counts['hot_pixels'] += sum((x,y) == (155,443) for _,x,y in pixels)
                    counts['empty'] += not pixels
                    counts['outside_support'] += r.window16 >= sync.job.stop
                    counts['after_sync'] += sync.state == 'SYNCHRONIZED'
                else:
                    counts['status'] += 1
            else:
                expected_controls.append((i, r.offset, r.raw))
            batch = sync.feed(i, r)
            if not batch.accepted:
                raise AssertionError((sync.state, sync.reason))
            consume(batch)

    for i in layers:
        send(i, inputs[i])
    for i in reversed(layers):
        send(i, inputs[i]+heartbeat(HZ), len(inputs[i]))
    if name in ('no_beam', 'noise_only'):
        if (sync.state != 'FAILED' or sync.reason != 'ambiguous' or received or controls
                or len(list(sync.retained())) != len(expected)+len(expected_controls)):
            raise AssertionError((sync.state, sync.reason))
    else:
        if sync.state != 'SYNCHRONIZED' or not received:
            raise AssertionError((sync.state, sync.reason))
        initial = len(received)
        for i in layers:
            prefix = inputs[i]+heartbeat(HZ)
            # Keep the physical arrival order intentionally different from time order.
            tail = wrapped_record(4, 0, HZ, 1, [0x9c00 | (HZ >> 8), 0xf000 | (HZ & 255)],
                                  PROFILE, tag_offset=0)
            for w in (HZ+2, HZ+1, HZ+100):
                tail += data_record(0, w, w, [(155,443)], PROFILE, tag_offset=0)
            send(i, prefix+tail+heartbeat(HZ+400), len(prefix))
        if len(received) <= initial:
            raise AssertionError('Live release stalled')
        consume(sync.finish())
        shifts = sync.job.result['offsets']
        corrected = [(w-shifts[i], i, offset, raw) for w, i, offset, raw in expected]
        corrected.sort(key=lambda row: row[0])  # stable on ties
        if (received != corrected or controls != expected_controls or sync.stats['bytes']
                or list(sync.retained()) or len(set(received)) != len(expected)):
            raise AssertionError('Missing, repeated, mutated or disordered observation')
        if name != 'ideal' and not counts['hot_pixels']:
            raise AssertionError('No hot pixels exercised')
    return dict(state=sync.state, reason=sync.reason, stats=dict(sync.stats), input=counts,
                corrected=len(received), timing=sync.job.result['timing'],
                offsets=sync.job.result['offsets'], events=markers)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--timeout', type=float, default=10.)
    args = parser.parse_args()
    results = {}
    for case in ('ideal', 'hot', 'suppressed', 'four', 'no_beam', 'noise_only'):
        results[case] = row = validate(case, 1729, args.timeout)
        print(case, row['state'], row['stats'], row['input'], flush=True)
    with args.output.open('x') as out:
        json.dump(results, out, indent=2)

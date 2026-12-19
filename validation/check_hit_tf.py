"""End-to-end in-memory check of trigger-free MXCR through fixed-width TFs."""
from io import BytesIO
import json
from math import floor

from mosaixReplayer.hit_buffer import HitSynchronizer
from mosaixReplayer.hit_tf import FixedTFBuilder
from mosaixReplayer.hit_time import CalibrationConfig
from mosaixReplayer.mxcr import decode, iter_records
from mosaixReplayer.mxcr_export import data_record
from validation.check_hit_buffer import heartbeat
from validation.check_hit_phase import OFFSETS
from validation.check_hit_time import CASES, HZ, PROFILE, TRUTH, streams


def validate(case):
    layers = (0, 1, 2, 4) if case == 'four' else tuple(range(6))
    truth = TRUTH if case == 'ideal' else OFFSETS
    params = CASES['ideal' if case == 'phase' else case]
    inputs = dict(streams(layers, 1729, *params, offsets=truth))
    cfg = CalibrationConfig(layers=layers, phase_tolerance=.25, timeout_s=30.)
    sync = HitSynchronizer(cfg, lambda event: None, max_hold_s=30.)
    builder = FixedTFBuilder(cfg, dict.fromkeys(layers, (0,)), suppressed=params[-1])
    expected, frames = [], []
    marker = {}

    def send(i, raw):
        for r in iter_records(BytesIO(raw)):
            if r.kind == 1:
                expected.append((i, r.window16, r.raw))
            frames.extend(builder.consume(sync.feed(i, r)))

    for i in layers:
        send(i, inputs[i])
    initial = len(expected)
    for i in reversed(layers):
        send(i, heartbeat(HZ))
    if sync.state != 'SYNCHRONIZED' or not frames:
        raise AssertionError(sync.reason)
    shifts = sync.job.result['offsets']
    if any(abs(shifts[i]-truth[i]) > .5 for i in layers):
        raise AssertionError(shifts)
    for i in layers:
        # One delayed packet and a common particle just beyond a TF edge.
        marker[i] = floor(20016.1 + truth[i])
        for w in (HZ+2, HZ+1, marker[i]):
            send(i, data_record(0, w, w, [(38, 5)], PROFILE, tag_offset=0))
        send(i, heartbeat(HZ+400))
    for i in layers:
        send(i, heartbeat(HZ+800))
    live_empty = sum(not f.observations and not f.partial for f in frames)
    frames.extend(builder.consume(sync.finish()))

    start = min(-v for v in shifts.values()) // 12
    stop = (HZ+800-min(shifts.values())+11) // 12
    if len(frames) != stop-start or not live_empty:
        raise AssertionError('Time coverage')
    actual, split = [], {}
    late = hits = 0
    for j, f in enumerate(frames):
        if (f.tf_id, f.begin, f.end, f.calibration_id) != (j, 12*(j+start), 12*(j+start+1), 1):
            raise AssertionError('ID or grid')
        partial = any(f.begin < -v or f.end > HZ+800-v for v in shifts.values())
        if f.partial != partial:
            raise AssertionError('Partial coverage')
        for row in f.observations:
            obs = row.observation
            i, w = obs.layer, obs.window
            if (row.calibration_id != 1 or row.window != w-shifts[i]
                    or not f.begin <= row.window < f.end):
                raise AssertionError('Assignment')
            if w == marker[i]:
                split[i] = f.begin
            late += obs.late
            hits += len(decode(obs.record, profile='plane0-20261217')['pixels'])
            actual.append((i, w, obs.record.raw))
    expected.sort(key=lambda x: x[1]-shifts[x[0]])
    if actual != expected or len(set(actual)) != len(expected) or late != len(layers):
        raise AssertionError('Lost, duplicated, changed or disordered DATA')
    if case == 'phase' and set(split.values()) != {20004, 20016}:
        raise AssertionError(split)
    return dict(case=case, offsets=shifts, initial=initial, data=len(actual), pixels=hits,
                frames=len(frames), partial=sum(f.partial for f in frames),
                live_empty=live_empty, late=late, particle_frame_begin=split)


if __name__ == '__main__':
    for case in ('ideal', 'phase', 'suppressed', 'four'):
        print(json.dumps(validate(case)), flush=True)

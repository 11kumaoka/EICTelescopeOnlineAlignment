"""Independent MXCR replayer and TempTF processes for the periodic alignment test."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import subprocess
import sys

from calibration.alignment.wire_segments import WireSource
from research_common import write_json, digest
from validation.check_direct_mxcr import endpoints, wait_ready


def receiver_capture(root, run_id):
    """Retain admitted MXTFs for the offline synchronization and lifecycle checks."""
    # The lifecycle test already uses root/boundary.json for its own assertions.
    control = root/'admission'/run_id  # The receiver derives the boundary Run ID from this name.
    control.mkdir(parents=True)
    (control/'admission.lock').touch(exist_ok=False)
    return [f'-Ptelescope_zmq_source:mxtf_control={control}',
            f'-Ptelescope_zmq_source:mxtf_audit={control}/transport.log',
            f'-Ptelescope_zmq_source:replay_directory={root}/received']


def wire_lines(root):
    """Stream a completed fixture in TF order, including older validation captures."""
    directory = root/'received'
    if not directory.exists() and not (root/'admission').exists():
        with (root/'builder/wire.jsonl').open('rb') as stream:
            yield from stream
        return
    count = json.loads((root/'eos.json').read_bytes())['data_messages_emitted']
    source = WireSource(directory)
    try:
        segment = source.limit
        if not segment or type(count) is not int or count < 0:
            raise ValueError('Invalid receiver segment size or EOS count')
        segments = (count + segment - 1) // segment
        if ((source.root/'sealed.u64').stat().st_size != 8 * segments
                or sum(1 for _ in source.root.glob('*.jsonl')) != segments):
            raise ValueError('Receiver segments disagree with EOS')
        for first in range(0, count, segment):
            stream, _ = source.select(first)
            for _ in range(min(segment, count-first)):
                line = stream.readline()
                if not line.endswith(b'\n'):
                    raise ValueError('Incomplete received MXTF segment')
                yield line
            if stream.read(1):
                raise ValueError('Extra data in received MXTF segment')
    finally:
        source.close()


def wire_digest(root):
    result = hashlib.sha256()
    for line in wire_lines(root):
        result.update(line)
    return result.hexdigest()


@contextmanager
def transport(args, sender, *, capture=None, calibration_ms=100):
    if not args.stream_podio:
        yield sender
        return

    root = args.output
    config = root/'planes.json'
    directory = root/'builder'
    active = list(range(5 if getattr(args, "five_inputs", None) else 6))
    layers = [dict(layer=i, endpoint=addr, gta_to_logical_tile=list(range(12)))
              for i, addr in zip(active, endpoints())]
    source = args.hit_planes or args.root/'full/mxcr'
    if args.hit_planes:
        for row in layers:
            row.update(active_gta=list(range(12)), zero_suppression=True)
    sources = [dict(layer=i, endpoint=row['endpoint'], method='connect', chip=f'sim-plane{i}',
                    file=str(source.resolve()/f'plane{i}.mxcr')) for i, row in enumerate(layers)]
    if capture is not None:
        for layer, src, record in zip(layers, sources, capture, strict=True):
            if (record['layer'] != src['layer'] or digest(Path(src['file'])) !=
                    record['hit' if args.hit_planes else 'periodic']):
                raise ValueError('Capture identity mismatch')
            src['chip'] = record['chip']
            if args.hit_planes:
                layer['active_gta'] = record['active_gta']
    mode = 'hit-correlation' if args.hit_planes else 'periodic-trigger'
    plan = dict(layers=layers, sources=sources, sync_mode=mode, active_layers=active)
    geometry = args.root/'geometry.json'
    if capture is None and geometry.is_file():
        from geometry.mosaix import load_config
        order = load_config(geometry).get('daq_planes')
        if order is not None:
            if len(active) != len(order):
                raise ValueError('Geometry and active inputs disagree')
            plan['daq_planes'] = order
            for row, src, plane in zip(layers, sources, order, strict=True):
                del row['layer'], src['layer']
                row['plane'] = plane
                src.update(plane=plane, chip=f'sim-plane{plane}',
                           file=str(source.resolve()/f'plane{plane}.mxcr'))
            # Use DAQ order on disk so both processes must resolve the mapping.
            for rows in (layers, sources):
                rows.sort(key=lambda row: row['plane'])
    write_json(config, plan)
    python = [sys.executable, '-B', '-m']
    replayer = python + ['validation.replay_periodic_planes', str(config)]
    # Simulated files are in time order. The active planes’ closing triggers suffice at
    # each controlled pause, including the last one before transport EOS.
    if capture is not None:
        replayer = python + ['mosaixReplayer.mxcr_filesink', 'send', str(config), '--end-marker',
                             '--chunk-size', '4096', '--timeout-ms', '120000']
    cmd = python + ['mosaixReplayer.direct_mxcr_zmq', '--input-config', str(config),
                    '--output-dir', str(directory), '--mxtf-sender', sender[0],
                    '--output-endpoint', sender[1], '--run-number', sender[2],
                    '--mxtf-ready', str(root/'ready.json'), '--idle-ms', '600000']
    if args.hit_planes:
        cmd += ['--sync-mode', mode, '--hit-lag-windows', '4' if capture else '0', '--calibration-timeout-ms', '300000']
        if calibration_ms != 100:
            cmd += ['--calibration-buffer-ms', str(calibration_ms)]
    elif capture:
        cmd += ['--progress-windows', '2', '--timeout-ms', '30000']
    else:
        cmd += ['--progress-windows', '0', '--timeout-ms', '5000']
    with subprocess.Popen(cmd) as builder:
        try:
            wait_ready(directory/'ready.json', builder)
            write_json(root/'transport.json', dict(builder=cmd, builder_pid=builder.pid, replayer=replayer))
            yield replayer
            if builder.wait(timeout=60):
                raise RuntimeError('TempTF failed')
        finally:
            if builder.poll() is None:
                builder.terminate()


def check_plane_monitoring(root, latest):
    """Cross-check Plane 06 window boundaries and parent totals, including empty TFs."""
    import ROOT
    from calibration.reconstruction.mosaix_snapshot import compare_snapshot
    from validation.check_subtf_windows import check as check_windows

    check_windows(root)
    counts = [0] * latest['timeframes']
    with (root/'tracks.jsonl').open() as stream:
        for row in map(json.loads, stream):
            tf = row['tfID']
            assert 0 <= tf < len(counts)
            counts[tf] += len(row['resolvedTracks'])
    with ROOT.TFile.Open(str(root/'monitoring.root')) as final, \
            ROOT.TFile.Open(str(root/'snapshots'/latest['file'])) as snapshot:
        for _ in compare_snapshot(final, snapshot, latest):
            pass
        graph = final.Get('tracks_per_timeframe')
        assert graph.GetN() == len(counts)
        for i, count in enumerate(counts):
            assert graph.GetPointX(i) == i and graph.GetPointY(i) == count, (i, count)
    print(root, 'parents', len(counts), 'resolved tracks', sum(counts), 'zero tracks', counts.count(0))


def check_stream(args):
    from validation.check_mosaix_podio import verify
    root = args.output
    summary = json.loads((root/'builder/summary.json').read_text())
    assert summary['frames'] == 7200 and summary['clean_input']
    five = getattr(args, 'five_inputs', None)
    geometry_config = args.root/'geometry.json'
    order = json.loads(geometry_config.read_text()).get('daq_planes') if geometry_config.is_file() else None
    assert summary.get('daq_planes') == order
    if order is not None:
        from calibration.alignment.mosaix_holdout import restore
        from validation.check_mosaix_rotations import check_surfaces
        sources = json.loads((root/'planes.json').read_text())['sources']
        assert sorted(s['plane'] for s in sources) == sorted(order)
        for src in sources:
            assert Path(src['file']).name == f"plane{src['plane']}.mxcr"
        for version in (0, 1):
            base = json.loads((args.root/'inputs/base.json').read_text())
            assert base['daq_planes'] == order
            if version:
                restore(base, json.loads((root/'mailbox/v1.json').read_text()))
            check_surfaces(root/'mille', version, base)
        assert json.loads((root/'builder/daq_planes.json').read_text())['daq_planes'] == order
        latest = json.loads((root/'snapshots/latest.json').read_text())
        assert latest['active_layer_mask'] == 63 and latest['timeframes'] == 7200
        check_plane_monitoring(root, latest)
        for i in range(1, 6):
            entries = latest['entries']
            assert entries[f'delta_time_ref0_l{i}'] == entries[f'delta_window_ref0_l{i}'] > 0
        snapshot = json.loads((root/'mailbox/v1.json').read_text())
        assert all(snapshot['cumulative_mm'][str(i)] == [0, 0, 0] for i in (0, 5))
    if five:
        plan = json.loads((root/'planes.json').read_text())
        for key in ('layers', 'sources'):
            assert [row['layer'] for row in plan[key]] == list(range(5))
        snapshot = json.loads((root/'mailbox/v1.json').read_text())
        identity = snapshot['identity']
        assert identity['active_layers'] == list(range(5))
        assert identity['fixed_layers'] == [0, 4] and identity['target_layers'] == [1, 2, 3]
        assert all(snapshot['cumulative_mm'][str(i)] == [0, 0, 0] for i in (0, 4, 5))
        assert {(e['layer'], e['axis']) for e in snapshot['estimates']} == {
            (layer, axis) for layer in (1, 2, 3) for axis in ('Y', 'Z')}
    if args.hit_planes:
        assert summary['sync_mode'] == 'hit-correlation' and list(summary['offsets'].values()) == [0]*(5 if five else 6)
    else:
        assert summary['counters']['publication_grace'] == 7200
    assert summary['payload_encoding'] == 'mxtf-flatbuffers'
    # The frozen sample is only a reference for quality and byte-stream checks.
    reference = (five or args.root/'inputs')/'training.jsonl'
    with reference.open() as expected:
        for i, line in enumerate(wire_lines(root)):
            frame, ref = json.loads(line), json.loads(next(expected))
            assert frame['timeframe_id'] == ref['timeframe_id'] == i
            assert frame.get('active_layer_mask', 63) == ref.get('active_layer_mask', 63) == (31 if five else 63)
            assert frame['hits'] == ref['hits'], i
            if five:
                assert all(hit[0] in range(5) for hit in frame['hits'])
        assert expected.read() == 'EOS 7200\n'
    stats = verify(root)
    assert stats['v0'] and stats['v1']
    stats['reference_sha256'] = digest(reference)
    write_json(root/'podio.json', dict(stats))


def compare_streams(first, second):
    """Compare the full audit by stable identity, ignoring scheduling and file order."""
    from validation.check_mosaix_batches import check_files
    from validation.check_mosaix_monitoring_tracking import records

    def load(root, name):
        return json.loads((root/name).read_text())

    assert load(first, 'podio.json') == load(second, 'podio.json')
    boundary = load(first, 'proof.json')['boundaries']
    assert boundary == load(second, 'proof.json')['boundaries']
    for version in range(len(boundary)):
        name = f'mailbox/v{version}.json'
        assert load(first, name)['snapshot_sha256'] == load(second, name)['snapshot_sha256']
    for name in ('children', 'tracks'):
        a, b = (records(root, name) for root in (first, second))
        for row, other in zip(a, b, strict=True):
            if name == 'children':
                version = max(i for i, start in enumerate(boundary) if start <= row['tfID'])
                assert row['alignmentVersion'] == version
                row.pop('physicsEventNumber')
                other.pop('physicsEventNumber')
            assert row == other, (name, row['tfID'], row['eventID'])
        print(name, len(a), 'identical')
    a, b = (check_files(root)[0] for root in (first, second))
    assert a == b and len(a) == load(first, 'podio.json')['selected']
    print('Mille', len(a), 'identical')


if __name__ == '__main__':
    from pathlib import Path
    compare_streams(*map(Path, sys.argv[1:]))

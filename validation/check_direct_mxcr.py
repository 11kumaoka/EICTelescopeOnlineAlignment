"""Validate direct MXCR Timeslices in the pinned EIC runtime."""

import argparse
from collections import Counter, defaultdict
from contextlib import ExitStack
from itertools import zip_longest
from heapq import merge
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from geometry.mosaix.cellid import encode
from mosaixReplayer.mxcr import (HEARTBEAT_HEADER, TRIGGER_HEADER, MixedStreamDecoder,
                                  decode, iter_records, read_header)
from mosaixReplayer.mxcr_export import data_record, header
from mosaixReplayer.mxcr_tf import DirectTFBuilder, Policy, WindowResolver
from research_common import digest, write_json

PROFILE = dict(info_high=1, field=0, sequence_modulus=256, flags=0)


def measure_capture(path):
    anomalies = Counter()

    def audit(reason, **_):
        anomalies[reason] += 1

    resolver = WindowResolver(Policy(), audit)
    counts = Counter()
    archive_late = resolved_late = 0
    with path.open('rb') as stream:
        read_header(stream)
        previous = None
        for record in iter_records(stream):
            counts[record.kind] += 1
            if record.kind == 2:
                if previous is not None:
                    counts['wraps'] += (record.local_absolute_window >> 16) - (previous >> 16)
                previous = record.local_absolute_window
            if record.kind == 1:
                decode(record, profile='plane0-20261217', verify_checksum=True)
                archive_late += previous is not None and (previous - record.window16) & 65535 == 1
            for raw, window, preceding in resolver.push(record):
                resolved_late += raw.kind == 1 and preceding is not None and window == preceding - 1
        stop = stream.tell()
    resolver.finish()
    return dict(records=dict(counts), one_window_late_raw=archive_late,
                one_window_late_resolved=resolved_late, anomalies=dict(anomalies), bytes=stop)


def benchmark_export(directory, frames):
    """Generate a paced 600-us RAW workload with one late hit per layer and TF."""
    directory.mkdir()
    sources = []
    period = 600_000_000
    for layer in range(6):
        source = f'layer{layer}'
        path, index = directory / f'{source}.mxcr', directory / f'{source}.jsonl'
        with path.open('xb') as stream, index.open('x') as schedule:
            def put(when, raw):
                print(json.dumps(dict(offset=stream.tell(), length=len(raw), scheduled_ps=when)), file=schedule)
                stream.write(raw)

            put(0, header(dict(source=dict(chip_name=source), acquisition=dict(
                clock_hz=40_000_000, sync_interval_cycles=2000))))
            initial = 65500 + 11 * layer
            for tf in range(frames + 1):
                local = initial + 12 * tf
                put(tf * period, TRIGGER_HEADER.pack(2, local & 65535, tf + 1, local + 1, layer * 17))
                if tf:
                    put(tf * period + 35_000_000, data_record(
                        layer, local - 1, tf, [(12, 12)], PROFILE, tag_offset=0))
            put(frames * period + 100_000_000, HEARTBEAT_HEADER.pack(3, 0, frames + 1, local + 3))
        sources.append(dict(layer=layer, chip=source, file=path.name, index=index.name,
                            sha256=digest(path), index_sha256=digest(index)))
    write_json(directory / 'manifest.json', dict(sources=sources))


def check_tick_invariance(export, output):
    """Change tick bytes only and replay with the same virtual arrival clock."""
    output.mkdir()
    sources = json.loads((export / 'manifest.json').read_text())['sources']

    def events(layer, raw_path):
        with raw_path.open('rb') as stream, (export / sources[layer]['index']).open() as index:
            for line in index:
                item = json.loads(line)
                yield item['scheduled_ps'] // 1000, layer, stream.read(item['length'])

    def replay(paths):
        audit = []
        builder = DirectTFBuilder(Policy(), [list(range(12))] * 6, audit.append)
        decoders = [MixedStreamDecoder() for _ in sources]
        documents = []
        last = 0
        for now, layer, data in merge(*(events(i, path) for i, path in enumerate(paths)),
                                      key=lambda event: event[:2]):
            decoder = decoders[layer]
            for packet in decoder.feed(data):
                if builder.layers[layer].timing is None:
                    builder.header(layer, decoder.header)
                builder.observe(layer, packet, now)
            documents.extend(builder.ready(now))
            last = now
        for decoder in decoders:
            decoder.finish()
        builder.finish_inputs()
        documents.extend(builder.ready(last, eos=True))
        builder.finish()
        return documents, audit

    originals = [export / row['file'] for row in sources]
    baseline = replay(originals)
    changed = {}
    for suffix, value in (('zero', 0), ('altered', 0xffffffff)):
        variants = []
        modified = 0
        for path in originals:
            target = output / f'{path.stem}-{suffix}.mxcr'
            raw = bytearray(path.read_bytes())
            with path.open('rb') as stream:
                read_header(stream)
                for record in iter_records(stream):
                    if record.kind == 2:
                        modified += record.sub_window_tick != value
                        struct.pack_into('<I', raw, record.offset + 16, value)
            target.write_bytes(raw)
            variants.append(target)
        if not modified or replay(variants) != baseline:
            raise ValueError(f'Trigger tick mutation changed TFs, audit or publication decisions: {suffix}')
        changed[suffix] = modified
    return dict(parents=len(baseline[0]), changed_trigger_ticks=changed,
                identical_fields=['sync', 'boundaries', 'hit_assignment', 'hit_times', 'publication', 'audit'])


def expected_streams(sources):
    """Independent fixture check using the nearest Trigger window for each DATA.

    The validation inputs have low delay and nearby Trigger anchors. This
    heuristic is only an oracle for those fixtures, never a builder input.
    """
    markers, hits = [], []
    for row in sources:
        triggers = {}
        pixels = defaultdict(Counter)
        last = None
        with Path(row['file']).open('rb') as stream:
            header = read_header(stream)
            for r in iter_records(stream):
                if r.kind == 2:
                    last = r.local_absolute_window
                    triggers[r.trigger_id] = last
                elif r.kind == 1:
                    decoded = decode(r, verify_checksum=True, profile='plane0-20261217')
                    if last is None and decoded['pixels']:
                        raise ValueError('E2E oracle requires first Trigger before the first hit')
                    if decoded['pixels']:
                        absolute = last + (r.window16 - last + 32768) % 65536 - 32768
                        pixels[absolute].update((decoded['gta'], col, row) for _, col, row in decoded['pixels'])
            markers.append((triggers, header.clock_hz, header.sync_interval_cycles))
            hits.append(pixels)
    return markers, hits


def verify_parents(sent, received, sources):
    markers, expected = expected_streams(sources)
    common = sorted(set.intersection(*(set(anchors) for anchors, _, _ in markers)))
    pairs = [(a, b) for a, b in zip(common, common[1:]) if b == a + 1 and
             any(anchors[a] != anchors[b] for anchors, _, _ in markers)]
    total_hits = checked = 0
    with sent.open() as parent_log, received.open() as event_log:
        for index, pair in enumerate(zip_longest(parent_log, event_log, pairs)):
            line, received_line, ids = pair
            if None in pair:
                raise ValueError(f'Parent counts differ at {index}')
            event, run, ns, weight, collection, metadata = json.loads(received_line)
            doc = json.loads(line)
            tf = doc['frame']
            if (line != metadata + '\n' or (event, run, ns, weight) != (index, 42, 0, 1)
                    or tuple(tf['trigger_ids']) != ids or doc['time_basis'] != 'nominal_window'):
                raise ValueError(f'Parent identity or metadata differs at {index}')
            edm = []
            for layer, (anchors, hz, cycles) in enumerate(markers):
                info = tf['layers'][f'layer{layer}']
                a, b = (anchors[trigger] for trigger in ids)
                origin = anchors[common[0]]
                if (info['window_begin'], info['window_end'], info['first_trigger_window']) != (a, b, origin):
                    raise ValueError(f'TF boundary differs at {index}, layer {layer}')
                wanted = {i: expected[layer][i] for i in range(a, b) if i in expected[layer]}
                for window in info['windows']:
                    absolute = window['absolute_window']
                    relative = absolute - origin
                    rows = window['hits'] + window['late_hits']
                    if (window['relative_window'] != relative
                            or window['nominal_start_seconds'] != [relative * cycles, hz]
                            or not a <= absolute < b):
                        raise ValueError(f'Window assignment differs at {index}, layer {layer}')
                    actual = Counter((row['tile'], row['pixel_x'], row['pixel_z']) for row in rows)
                    if actual != wanted.pop(absolute, Counter()):
                        raise ValueError(f'Hit coordinates differ at {index}, layer {layer}, window {absolute}')
                    ps = (absolute - a) * cycles * 10**12 // hz
                    edm.extend([encode(layer, row['tile'], row['pixel_x'], row['pixel_z']),
                                1, ps if ps < 2**31 else -2**31] for row in rows)
                if wanted:
                    raise ValueError(f'Missing hits at {index}, layer {layer}')
            if edm != collection:
                raise ValueError(f'MosaixRawHits differs at {index}')
            checked += 1
            total_hits += len(edm)
    return checked, total_hits


def wait_ready(path, process):
    deadline = time.monotonic() + 60
    while not path.is_file():
        if process.poll() is not None or time.monotonic() > deadline:
            raise RuntimeError(f'Process failed to open {path}')
        time.sleep(.025)


def peak_kib(pid):
    try:
        for line in Path(f'/proc/{pid}/status').read_text().splitlines():
            if line.startswith('VmHWM:'):
                return int(line.split()[1])
    except (FileNotFoundError, ProcessLookupError):
        pass
    return 0


def endpoints():
    with ExitStack() as stack:
        sockets = [stack.enter_context(socket.socket()) for _ in range(6)]
        for s in sockets:
            s.bind(('127.0.0.1', 0))
        return [f'tcp://127.0.0.1:{s.getsockname()[1]}' for s in sockets]


def run(export, output, build, *, speed=1, chunk_size=65536, threads=1,
        extra_plugins=(), extra_parameters=(), audit_parent=True, eicrecon_env=None, on_ready=None,
        mxtf_endpoint=None):
    output = output.resolve()
    output.mkdir()
    build = build.resolve()
    addresses = endpoints()
    sources = json.loads((export / 'manifest.json').read_text())['sources']
    for i, source in enumerate(sources):
        for key in ('file', 'index'):
            source[key] = str((export / source[key]).resolve())
        source.update(endpoint=addresses[i], method='connect')
    send_config = output / 'replay.json'
    input_config = output / 'input.json'
    write_json(send_config, dict(sources=sources))
    write_json(input_config, dict(layers=[dict(layer=i, endpoint=endpoint,
                                              gta_to_logical_tile=list(range(12)))
                                         for i, endpoint in enumerate(addresses)]))
    builder_log = output / 'builder'
    with TemporaryDirectory(prefix='direct-mxcr-') as socket_dir, ExitStack() as stack:
        downstream = mxtf_endpoint or f'ipc://{socket_dir}/parent'
        resource = 'mosaix-tf-ack:'
        sender = ['--etfb-sender', str(build / 'streaming_zeromq/MosaixTimeframeSender')]
        if mxtf_endpoint:
            resource = 'mosaix-mxtf-ack:'
            sender = ['--mxtf-sender', str(build / 'streaming_zeromq/MosaixMxtfSender'),
                      '--mxtf-ready', str(output / 'ready.json')]
            extra_parameters = [*extra_parameters, '-Ptelescope_zmq_source:run_number=42',
                                '-Ptelescope_zmq_source:integration_window_ps=50000000']
        env = os.environ | {'JANA_PLUGIN_PATH': f'{build}:{os.environ.get("JANA_PLUGIN_PATH", "")}'}
        processes = []

        def launch(command, name, process_env=env):
            log = stack.enter_context((output / f'{name}.log').open('x'))
            process = subprocess.Popen(command, env=process_env, stdout=log, stderr=subprocess.STDOUT)
            processes.append(process)
            return process

        try:
            parent_plugins = ('MosaixParentAudit',) if audit_parent else ()
            parent_parameters = [
                f'-Pmosaix_audit:output={output / "events.jsonl"}',
                f'-Pmosaix_audit:timing_output={output / "event-times.txt"}',
            ] if audit_parent else []
            plugins = ','.join(('log', 'TelescopeStreaming', *parent_plugins, *extra_plugins))
            eicrecon = launch(['eicrecon', '-Pplugins_to_ignore=default',
                               f'-Pplugins={plugins}', f'-Pnthreads={threads}',
                               *extra_parameters,
                               *parent_parameters,
                               '-Ptelescope_zmq_source:run_id=direct-mxcr',
                               f'-Ptelescope_zmq_source:ready_file={output / "ready.json"}',
                               f'-Ptelescope_zmq_source:eos_file={output / "eos.json"}',
                               resource + downstream], 'eicrecon', env | (eicrecon_env or {}))
            wait_ready(output / 'ready.json', eicrecon)
            if on_ready:
                on_ready()
            builder = launch([sys.executable, '-B', '-m', 'mosaixReplayer.direct_mxcr_zmq',
                              '--input-config', str(input_config), '--output-dir', str(builder_log),
                              *sender,
                              '--output-endpoint', downstream, '--run-number', '42',
                              '--timeout-ms', '1000', '--idle-ms', '30000'], 'builder')
            wait_ready(builder_log / 'ready.json', builder)
            replayer = launch([sys.executable, '-B', '-m', 'mosaixReplayer.mxcr_filesink', 'send',
                               str(send_config), '--chunk-size', str(chunk_size), '--speed', str(speed),
                               '--timeout-ms', '30000', '--end-marker'], 'replayer')
            peak = 0
            deadline = time.monotonic() + 300
            while any(p.poll() is None for p in processes):
                peak = max(peak, peak_kib(eicrecon.pid))
                if any(p.returncode not in (None, 0) for p in processes):
                    raise RuntimeError(f'Direct MXCR child failed. See {output}')
                if time.monotonic() > deadline:
                    raise RuntimeError(f'Direct MXCR session timed out. See {output}')
                time.sleep(.025)
            if any(p.returncode for p in processes):
                raise RuntimeError(f'Direct MXCR child failed. See {output}')
            exit_ns = time.monotonic_ns()
        finally:
            for process in processes:
                if process.poll() is None:
                    process.kill()
                    process.wait()

    summary = json.loads((builder_log / 'summary.json').read_text())
    eos = json.loads((output / 'eos.json').read_text())
    if mxtf_endpoint:
        if (eos['payload_encoding'], eos['eos_sequence']) != ('mxtf-flatbuffers', summary['frames']):
            raise ValueError('Wrong MXTF EOS')
    if not audit_parent or mxtf_endpoint:
        if eos['data_messages_emitted'] != summary['frames']:
            raise ValueError('Wrong EICrecon EOS count')
        return summary | {'seconds_through_eicrecon_exit': (exit_ns - summary['first_receive_ns']) / 1e9}
    count, hits = verify_parents(builder_log / 'parents.jsonl', output / 'events.jsonl', sources)
    if eos['data_messages_emitted'] != count or count != summary['frames']:
        raise ValueError('Wrong EICrecon EOS count')
    event_times = dict(tuple(map(int, line.split())) for line in (output / 'event-times.txt').read_text().splitlines())
    delays = sorted((event_times[row['index']] - row['boundary_received_ns']) / 1e6
                    for row in map(json.loads, (builder_log / 'latencies.jsonl').read_text().splitlines()))
    if not delays or len(delays) != count or delays[0] < 0:
        raise ValueError('Missing or inconsistent parent latency measurements')
    elapsed = (exit_ns - summary['first_receive_ns']) / 1e9
    result = dict(parents=count, hits=hits, transport_tf_per_s=count / summary['elapsed_s'],
                  through_eicrecon_exit_tf_per_s=count / elapsed, eicrecon_peak_rss_kib=peak,
                  boundary_to_jana_ms={str(q): delays[int(q * (len(delays) - 1))] for q in (.5, .95, .99)},
                  **summary)
    write_json(output / 'verification.json', result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--export', type=Path)
    mode.add_argument('--measured', type=Path)
    mode.add_argument('--benchmark', type=int)
    mode.add_argument('--tick-invariance', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--build', type=Path)
    parser.add_argument('--speed', type=float, default=1)
    parser.add_argument('--chunk-size', type=int, default=65536)
    args = parser.parse_args()
    if args.measured:
        result = measure_capture(args.measured)
    elif args.tick_invariance:
        if args.output is None:
            parser.error('Expected --output for rewritten MXCR fixtures')
        result = check_tick_invariance(args.tick_invariance, args.output)
    else:
        if args.build is None or args.output is None:
            parser.error('Expected --build and --output for EICrecon validation')
        export = args.export
        if args.benchmark is not None:
            if args.benchmark <= 0:
                parser.error('The benchmark needs at least one TF')
            export = args.output.with_name(args.output.name + '-input')
            benchmark_export(export, args.benchmark)
        result = run(export, args.output, args.build, speed=args.speed, chunk_size=args.chunk_size)
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()

"""Receive active MXCR byte streams and publish one parent Timeslice per established TF."""

import argparse
from contextlib import ExitStack, closing
import json
from pathlib import Path
import resource
import subprocess
import time

import zmq

from research_common import write_json

from . import mxtf
from .plane_map import check_chip, logical_rows
from .subtf_windows import WindowLog
from .hit_pipeline import HitPipeline, incoming
from .mxcr import FormatError, MixedStreamDecoder
from .mxcr_filesink import MAX_CHUNK
from .acquisition_log import AcquisitionLog
from .mxcr_tf import DirectTFBuilder, LEGACY_LAYERS, Policy, layer_ids


def stop_sender(process):
    if process.poll() is None:
        process.kill()
        process.wait()
    if not process.stdin.closed:
        process.stdin.close()


def receive(endpoints, mappings, output, *, sender, downstream, run=0, policy=Policy(),
            idle_ms=10000, mxtf_ready=None, active_layers=LEGACY_LAYERS, hit_options=None, profile_stream=False,
            daq_planes=None, skip_reversed_stf=False, compact_stream=False, expected_chips=None):
    if skip_reversed_stf and hit_options is not None:
        raise ValueError('Skipping reversed STF requires periodic-trigger synchronization')
    width_ps = None
    if mxtf_ready is not None:
        ready = json.loads(mxtf_ready.read_text())
        width_ps = mxtf.receiver_width(ready, downstream, run)
    encoding = 'MXTF' if width_ps is not None else 'ETFB'
    active = layer_ids(active_layers)
    if active != LEGACY_LAYERS and mxtf_ready is None:
        raise ValueError('ETFB requires layers 0..5. Use MXTF for other layer configurations')
    if len(endpoints) != len(active) or len(set(endpoints)) != len(active) or idle_ms <= 0:
        raise ValueError('Expected distinct receiver endpoints per active layer and a positive idle timeout')
    output.mkdir(parents=True)
    if daq_planes is not None:
        write_json(output/'daq_planes.json', dict(daq_planes=daq_planes, endpoints=endpoints))
    with zmq.Context() as zmq_context, ExitStack() as stack:
        audit = stack.enter_context((output / 'audit.jsonl').open('x'))
        parents = latencies = wire = None
        if not compact_stream:
            parents = stack.enter_context((output / 'parents.jsonl').open('x'))
            latencies = stack.enter_context((output / 'latencies.jsonl').open('x'))
        if profile_stream:
            # A live set reader must see the projection before the sender publishes the TF.
            wire = stack.enter_context((output / 'wire.jsonl').open('x', buffering=1 if compact_stream else -1))

        windows = (WindowLog(stack, output / 'subtf-windows.jsonl', active, run, ready.get('run_id'))
                   if mxtf_ready is not None else None)

        acquisition = AcquisitionLog(stack, output, run, ready.get('run_id')) if windows else None

        def report(row):
            # Keep all issues and exclusions, including the per-trigger coverage proof.
            if compact_stream and (row.get('kind') in ('trigger', 'heartbeat', 'readout_status')
                                   or row.keys() == {'progress'}):
                return
            print(json.dumps(row), file=audit)

        if hit_options is not None:
            if width_ps is None:
                raise ValueError('Hit correlation requires MXTF output')
            builder = HitPipeline(hit_options['rows'], width_ps, report, hit_options)
        else:
            builder = DirectTFBuilder(policy, mappings, report, run=run, active_layers=active,
                                      skip_reversed_stf=skip_reversed_stf)
            parser = {i: MixedStreamDecoder() for i in active}
        sender_log = stack.enter_context((output / 'sender.log').open('x'))
        command = [str(sender), downstream, str(run)]
        if hit_options is not None or profile_stream:
            command.append(str(output / 'acks.txt'))
        process = subprocess.Popen(command, stdin=subprocess.PIPE,
                                   stdout=sender_log, stderr=subprocess.STDOUT)
        stack.callback(stop_sender, process)

        def bind(owner):
            sockets = {}
            poller = zmq.Poller()
            for layer, endpoint in zip(active, endpoints):
                socket = owner.enter_context(zmq_context.socket(zmq.PULL))
                socket.rcvhwm = 32
                socket.maxmsgsize = MAX_CHUNK
                socket.linger = 0
                socket.bind(endpoint)
                sockets[socket] = layer
                poller.register(socket, zmq.POLLIN)
            return sockets, poller

        started = last = time.monotonic_ns()
        first_rx = None
        clean = True

        def send(parent, projected, closed_at):
            if parents is not None or projected is None:
                line = json.dumps(parent, separators=(',', ':')) + '\n'
                if parents is not None:
                    parents.write(line)
            if projected is not None:
                line = json.dumps(projected, separators=(',', ':')) + '\n'
            if wire is not None:
                wire.write(line)
            if acquisition:
                acquisition.append(parent)
            process.stdin.write(line.encode())
            process.stdin.flush()
            if windows is not None:
                windows.append(parent)
            if latencies is not None:
                print(json.dumps(dict(index=parent['frame']['index'],
                                      boundary_received_ns=closed_at,
                                      enqueued_ns=time.monotonic_ns())), file=latencies)

        def publish(now, *, eos=False):
            for parent, closed_at in builder.ready(now, eos=eos):
                send(parent, mxtf.project(parent, width_ps) if width_ps is not None else None, closed_at)

        extra = {}
        try:
            if hit_options is not None:
                with closing(incoming(bind, output, endpoints, idle_ms, builder.poll)) as chunks:
                    for now, layer, raw in chunks:
                        builder.feed(now, layer, raw, send)
                extra = builder.finish(now, send)
                first_rx = builder.first_rx
            else:
                sockets, poller = bind(stack)
                write_json(output / 'ready.json', dict(endpoints=endpoints))
                while sockets:
                    events = poller.poll(1)
                    now = time.monotonic_ns()
                    if events:
                        last = now
                        if first_rx is None:
                            first_rx = now
                    for socket, _ in events:
                        layer = sockets[socket]
                        raw = socket.recv()
                        stream = parser[layer]
                        had_header = stream.header is not None
                        try:
                            if raw:
                                for record in stream.feed(raw):
                                    if builder.layers[layer].timing is None:
                                        builder.header(layer, stream.header)
                                    builder.observe(layer, record, now)
                            else:
                                stream.finish()
                        except (FormatError, ValueError) as error:
                            fields = dict(detail=str(error))
                            if isinstance(error, FormatError):
                                fields['offset'] = error.offset
                            builder.report(layer, 'invalid_input', **fields)
                            clean = False
                        else:
                            if width_ps is not None and not had_header and stream.header is not None:
                                if expected_chips:
                                    check_chip(layer, stream.header, expected_chips.get(layer))
                                mxtf.check_width(layer, stream.header.clock_hz,
                                                 stream.header.sync_interval_cycles, width_ps)
                            if raw:
                                continue
                        poller.unregister(socket)
                        sockets.pop(socket)
                    publish(now)
                    if now - last >= idle_ms * 1_000_000:
                        for layer in sockets.values():
                            builder.report(layer, 'invalid_input', detail='missing stream end before idle timeout')
                        clean = False
                        break
                builder.finish_inputs()
                publish(time.monotonic_ns(), eos=True)
                builder.finish()
            process.stdin.write(f'EOS {builder.count}\n'.encode())
            process.stdin.close()
            if process.wait(timeout=idle_ms / 1000):
                raise ValueError(f'{encoding} sender failed, see {output / "sender.log"}')
            end = time.monotonic_ns()
        except Exception as error:
            report(dict(error=str(error)))
            raise
        finally:
            stop_sender(process)
        stats = builder.stats if hit_options is None else builder.sync.stats
        result = dict(**extra, frames=builder.count, counters=dict(stats), clean_input=clean,
                      elapsed_s=(end - (first_rx or started)) / 1e9,
                      first_receive_ns=first_rx, transport_eos_ns=end,
                      builder_peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        if compact_stream:
            result['compact_stream'] = True
        if skip_reversed_stf:
            result['skipped_reversed_stf'] = stats['skipped_reversed_stf']
        result[f'{encoding.lower()}_sender_peak_rss_kib'] = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
        if width_ps is not None:
            result.update(payload_encoding='mxtf-flatbuffers', integration_window_ps=width_ps)
        if daq_planes is not None:
            result['daq_planes'] = daq_planes
        write_json(output / 'summary.json', result)
        if not clean:
            raise ValueError(f'Invalid or incomplete MXCR input, see {output / "audit.jsonl"}')
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input-config', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    senders = parser.add_mutually_exclusive_group(required=True)
    senders.add_argument('--etfb-sender', type=Path)
    senders.add_argument('--mxtf-sender', type=Path)
    parser.add_argument('--mxtf-ready', type=Path, help='Current EICrecon MXTF ready receipt')
    parser.add_argument('--output-endpoint', required=True)
    parser.add_argument('--run-number', type=int, default=0)
    parser.add_argument('--idle-ms', type=int, default=10000)
    parser.add_argument('--wait-ms', type=int, default=4)
    parser.add_argument('--progress-windows', type=int, default=2)
    parser.add_argument('--timeout-ms', type=int, default=100)
    parser.add_argument('--counter-lag-windows', type=int, default=64)
    parser.add_argument('--profile-stream', action='store_true', help='Journal MXTF projections and ACK times')
    parser.add_argument('--compact-stream', action='store_true',
                        help='Omit parent copies, latency and routine audit rows. Keep exclusions and errors.')
    parser.add_argument('--sync-mode', choices=('periodic-trigger', 'hit-correlation'),
                        default='periodic-trigger')
    parser.add_argument('--skip-reversed-stf', action=argparse.BooleanOptionalAction, default=None,
                        help='In periodic-trigger mode, skip the STF for all active layers if any layer '
                             'has a reversed or ambiguous per-GTA Window16 transition (default on for periodic MXTF)')
    parser.add_argument('--reference-layer', type=int, default=0)
    parser.add_argument('--calibration-min-pairs', type=int, default=20)
    parser.add_argument('--calibration-buffer-ms', type=int, default=100)
    parser.add_argument('--calibration-timeout-ms', type=int, default=10000)
    parser.add_argument('--offset-radius', type=int, default=512)
    parser.add_argument('--max-buffer-records', type=int, default=2000000)
    parser.add_argument('--max-buffer-bytes', type=int, default=192 << 20)
    parser.add_argument('--hit-lag-windows', type=int, default=4)
    parser.add_argument('--tf-width-us', type=int, default=600)
    args = parser.parse_args()
    if args.skip_reversed_stf is None:
        args.skip_reversed_stf = bool(args.mxtf_sender) and args.sync_mode == 'periodic-trigger'
    if args.skip_reversed_stf and args.sync_mode != 'periodic-trigger':
        parser.error('--skip-reversed-stf requires --sync-mode periodic-trigger')
    if args.profile_stream and not args.mxtf_sender:
        parser.error('--profile-stream requires MXTF')
    if bool(args.mxtf_sender) != bool(args.mxtf_ready):
        parser.error('--mxtf-sender and --mxtf-ready must be used together')
    try:
        config = json.loads(args.input_config.read_text())
        rows = logical_rows(config, 'layers')
        default = range(len(config['daq_planes'])) if 'daq_planes' in config else LEGACY_LAYERS
        active = layer_ids(config.get('active_layers', default))
        if layer_ids(row['layer'] for row in rows) != active:
            raise ValueError('Receiver layers must match active_layers')
        if args.mxtf_sender and any(row.get('calibration_offset_ps', 0) != 0 for row in rows):
            raise ValueError('Nonzero calibration_offset_ps unsupported in MXTF')
        hit = None
        if args.sync_mode == 'hit-correlation':
            hit = dict(rows=rows, width=args.tf_width_us,
                       calibration=dict(reference=args.reference_layer, radius=args.offset_radius,
                                        min_pairs=args.calibration_min_pairs,
                                        calibration_ms=args.calibration_buffer_ms,
                                        timeout_s=args.calibration_timeout_ms / 1000),
                       buffer=dict(max_records=args.max_buffer_records, max_bytes=args.max_buffer_bytes,
                                   lag=args.hit_lag_windows,
                                   max_hold_s=args.calibration_timeout_ms / 1000))
        result = receive([row['endpoint'] for row in rows],
                         [row['gta_to_logical_tile'] for row in rows], args.output_dir,
                         sender=args.etfb_sender or args.mxtf_sender, mxtf_ready=args.mxtf_ready,
                         downstream=args.output_endpoint, run=args.run_number, active_layers=active,
                         policy=Policy(args.wait_ms, args.progress_windows, args.timeout_ms,
                                       args.counter_lag_windows), idle_ms=args.idle_ms, hit_options=hit, profile_stream=args.profile_stream,
                         daq_planes=config.get('daq_planes'), skip_reversed_stf=args.skip_reversed_stf,
                         compact_stream=args.compact_stream,
                         expected_chips={r['layer']: r['expected_chip'] for r in rows if 'expected_chip' in r})
        print(json.dumps(result))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, zmq.ZMQError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()

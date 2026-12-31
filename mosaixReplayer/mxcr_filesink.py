"""Send intact MXCR files to FairMQ FileSink single-part PULL channels."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import hashlib
from itertools import chain
import json
import math
import os
from pathlib import Path
import signal
import struct
import subprocess
import sys
from threading import Barrier, BrokenBarrierError
import time

from geometry.mosaix.cellid import MAX_LAYERS
from research_common import digest
from .plane_map import logical_rows
from .mxcr import decode, iter_triggers, read_header, records

ENVELOPE = struct.Struct('<8sIHHQQqq256s')
MAX_CHUNK = 1024 * 1024


def load_sources(config):
    rows = logical_rows(json.loads(config.read_text()), 'sources')
    if not 1 <= len(rows) <= MAX_LAYERS:
        raise ValueError(f'Expected one to {MAX_LAYERS} source entries')
    layers, endpoints = set(), set()
    for row in rows:
        layer = row['layer']
        if type(layer) is not int or not 0 <= layer < MAX_LAYERS or layer in layers:
            raise ValueError(f'Expected distinct layer numbers in 0–{MAX_LAYERS - 1}')
        layers.add(layer)
        endpoint = row['endpoint']
        if (not endpoint.startswith('tcp://') or endpoint in endpoints
                or row['method'] not in ('connect', 'bind')):
            raise ValueError('Invalid or duplicate TCP endpoint or method')
        endpoints.add(endpoint)
        path = Path(row['file'])
        row['file'] = config.parent / path
        if 'index' in row:
            row['index'] = config.parent / row['index']
            if row.get('index_sha256') != digest(row['index']):
                raise ValueError(f'Layer {layer}: index digest mismatch')
        chip = row['chip']
        if not isinstance(chip, str) or not chip:
            raise ValueError('Expected an explicit chip name')
    return rows


def inspect_source(row, data_only):
    sha = hashlib.sha256()
    with row['file'].open('rb') as stream:
        header = read_header(stream)
        if header.metadata.get('source', {}).get('chip_name') != row['chip']:
            raise ValueError(f"Layer {row['layer']}: chip identity mismatch")
        count = None
        if data_only:
            count = 0
            sha.update(header.raw)
            for record in records(stream):
                decode(record)
                sha.update(record.raw)
                count += 1
        else:
            stream.seek(0)
            for chunk in iter(lambda: stream.read(MAX_CHUNK), b''):
                sha.update(chunk)
        return dict(bytes=stream.tell(), sha256=sha.hexdigest(), records=count)


def scheduled_ranges(row, size):
    offset = last = 0
    with row['index'].open() as stream:
        for line in stream:
            entry = json.loads(line)
            if (entry.keys() != {'offset', 'length', 'scheduled_ps'}
                    or any(type(value) is not int for value in entry.values())
                    or entry['offset'] != offset or not 0 < entry['length'] <= size - offset
                    or not last <= entry['scheduled_ps'] < 2**63):
                raise ValueError(f"Layer {row['layer']}: invalid schedule at offset {offset}")
            last = entry['scheduled_ps']
            offset += entry['length']
            yield last, entry['length']
    if offset != size:
        raise ValueError(f"Layer {row['layer']}: schedule does not cover the file")


def chunks(stream, row, size, chunk_size):
    if 'index' not in row:
        for data in iter(lambda: stream.read(chunk_size), b''):
            yield 0, data
        return
    buffered = bytearray()
    previous = 0
    for when, length in scheduled_ranges(row, size):
        if when != previous and buffered:
            yield previous, bytes(buffered)
            buffered.clear()
        previous = when
        while length:
            step = min(chunk_size - len(buffered), length)
            data = stream.read(step)
            if len(data) != step:
                raise ValueError('Source truncated during scheduled replay')
            length -= step
            buffered.extend(data)
            if len(buffered) == chunk_size:
                yield when, bytes(buffered)
                buffered.clear()
    if buffered:
        yield previous, bytes(buffered)
    if stream.read(1):
        raise ValueError('Unexpected trailing bytes during scheduled replay')


def trigger_boundaries(stream, layer):
    """Yield (increasing Trigger ID, byte end), preserving original byte ranges.

    The header and all records before the first trigger belong to its first
    range. Duplicate IDs remain in the following byte range (or the tail).
    A backwards Trigger ID has no unambiguous shared epoch: fail explicitly.
    Window16 wrap/regressions are not used to order the replay.
    """
    read_header(stream)
    previous = None
    for record in iter_triggers(stream):
        trigger_id = record.trigger_id
        if previous is not None and trigger_id < previous:
            raise ValueError(f'Layer {layer}: Trigger ID regression {previous} -> '
                             f'{trigger_id} at offset {record.offset}')
        if trigger_id != previous:
            previous = trigger_id
            yield trigger_id, stream.tell()


def trigger_rounds(boundaries):
    """Merge layer-local trigger ranges by ID, never by record/byte count.

    Each round contains only layers with that ID. A missing ID is not invented:
    the corresponding layer waits until its next actual trigger. Only one
    lookahead boundary per layer is retained.
    """
    cursors = {layer: iter(values) for layer, values in boundaries.items()}
    heads = {layer: next(cursor, None) for layer, cursor in cursors.items()}
    missing = [layer for layer, head in heads.items() if head is None]
    if missing:
        raise ValueError(f'No Periodic Trigger in layers {missing}')
    while any(head is not None for head in heads.values()):
        trigger_id = min(head[0] for head in heads.values() if head is not None)
        ends = {layer: head[1] for layer, head in heads.items()
                if head is not None and head[0] == trigger_id}
        yield trigger_id, ends
        # The caller must finish sending the entire round before advancing.
        for layer in ends:
            heads[layer] = next(cursors[layer], None)


def _wait_for_builder(summary, timeout_ms):
    """Keep PUSH sockets open until the local builder consumes all end markers."""
    deadline = time.monotonic() + timeout_ms / 1000
    while True:
        try:
            receipt = json.loads(summary.read_bytes())
        except (FileNotFoundError, json.JSONDecodeError):
            # The builder creates its file exclusively and then writes the JSON.
            if time.monotonic() >= deadline:
                raise TimeoutError(f'No complete builder receipt: {summary}')
            time.sleep(0.05)
            continue
        if receipt.get('clean_input') is not True:
            raise ValueError(f'Builder reported incomplete MXCR input: {summary}')
        return


def send_trigger_synchronized(rows, expected, chunk_size, timeout_ms, hwm, *, end_marker,
                              builder_summary=None):
    """Enqueue original byte ranges in shared Trigger-ID rounds.

    Unlike the independent workers, no source can enqueue a later trigger
    round before the current round's participating sources have enqueued their
    complete ranges. The optional receipt is local to the builder, outside ZeroMQ.
    """
    import zmq

    if builder_summary is not None and (not end_marker or builder_summary.exists()):
        raise ValueError('Expected end markers and a fresh builder summary path')
    with zmq.Context() as context, ExitStack() as stack:
        states = {}
        boundaries = {}
        for row, wanted in zip(rows, expected):
            layer = row['layer']
            scan = stack.enter_context(row['file'].open('rb'))
            stream = stack.enter_context(row['file'].open('rb'))
            sock = stack.enter_context(context.socket(zmq.PUSH))
            sock.sndhwm = hwm
            sock.sndtimeo = timeout_ms
            sock.linger = timeout_ms
            sock.immediate = 1
            getattr(sock, row['method'])(row['endpoint'])
            states[layer] = dict(row=row, wanted=wanted, stream=stream, sock=sock,
                                 sha=hashlib.sha256(), total=0, chunks=0, max_send_ns=0,
                                 trigger_count=0, first_trigger_id=None, last_trigger_id=None)
            boundaries[layer] = trigger_boundaries(scan, layer)

        def enqueue(layer, end):
            state = states[layer]
            if not state['total'] <= end <= state['wanted']['bytes']:
                raise ValueError(f'Layer {layer}: invalid trigger range end {end}')
            while state['total'] < end:
                length = min(chunk_size, end - state['total'])
                data = state['stream'].read(length)
                if len(data) != length:
                    raise ValueError(f'Layer {layer}: source truncated during trigger replay')
                before = time.monotonic_ns()
                state['sock'].send(data)
                state['max_send_ns'] = max(state['max_send_ns'], time.monotonic_ns() - before)
                state['sha'].update(data)
                state['total'] += length
                state['chunks'] += 1

        rounds = trigger_rounds(boundaries)
        # Validate the presence of a trigger in every source before sending.
        first = next(rounds)
        for layer, state in states.items():
            if not state['sock'].poll(timeout_ms, zmq.POLLOUT):
                raise TimeoutError(f'Layer {layer}: no writable FileSink peer')
        origin = time.monotonic_ns()
        common = incomplete = 0
        for trigger_id, ends in chain((first,), rounds):
            for layer, end in ends.items():
                enqueue(layer, end)
                state = states[layer]
                if state['trigger_count'] == 0:
                    state['first_trigger_id'] = trigger_id
                state['last_trigger_id'] = trigger_id
                state['trigger_count'] += 1
            if len(ends) == len(states):
                common += 1
            else:
                incomplete += 1
            if (common + incomplete) % 10000 == 0:
                print(f'Trigger replay: ID {trigger_id}, common rounds {common}, '
                      f'incomplete rounds {incomplete}', file=sys.stderr, flush=True)

        # Send every byte after the last trigger, in bounded round-robin chunks.
        tail_bytes = {layer: state['wanted']['bytes'] - state['total']
                      for layer, state in states.items()}
        while any(state['total'] < state['wanted']['bytes'] for state in states.values()):
            for layer, state in states.items():
                enqueue(layer, min(state['total'] + chunk_size, state['wanted']['bytes']))
        for layer, state in states.items():
            if (state['stream'].read(1) or state['total'] != state['wanted']['bytes']
                    or state['sha'].hexdigest() != state['wanted']['sha256']):
                raise ValueError(f'Layer {layer}: input changed during trigger replay')
        # Do not advertise normal EOS until all sources have passed byte verification.
        if end_marker:
            for state in states.values():
                state['sock'].send(b'')
        elapsed = time.monotonic_ns() - origin
        if builder_summary is not None:
            _wait_for_builder(builder_summary, timeout_ms)
        results = [dict(state['wanted'], **{k: state['row'][k] for k in ('layer', 'plane')
                                           if k in state['row']}, chunks=state['chunks'],
                        max_send_ns=state['max_send_ns'], enqueue_elapsed_ns=elapsed,
                        trigger_count=state['trigger_count'],
                        first_trigger_id=state['first_trigger_id'],
                        last_trigger_id=state['last_trigger_id'], trailing_bytes=tail_bytes[layer])
                   for layer, state in states.items()]
    return dict(mode='periodic-trigger-synchronized', chunk_bytes=chunk_size,
                sender_hwm=hwm, common_trigger_rounds=common,
                incomplete_trigger_rounds=incomplete, sources=results,
                completion=('builder_clean_input' if builder_summary is not None
                            else 'enqueued_only_verify_filesink_output'))


def send(config, chunk_size, timeout_ms, hwm, data_only, speed=1., *, end_marker=False,
         trigger_synchronized=False, builder_summary=None):
    import zmq

    if not 1 <= chunk_size <= MAX_CHUNK or timeout_ms <= 0 or hwm <= 0 or not 0 < speed < math.inf:
        raise ValueError('Invalid chunk size, timeout or HWM')
    rows = load_sources(config)
    if trigger_synchronized and (data_only or speed != 1. or any('index' in row for row in rows)):
        raise ValueError('Trigger-synchronized replay requires mixed MXCR without schedule or speed override')
    expected = [inspect_source(row, data_only) for row in rows]
    if trigger_synchronized:
        return send_trigger_synchronized(rows, expected, chunk_size, timeout_ms, hwm,
                                         end_marker=end_marker, builder_summary=builder_summary)
    if builder_summary is not None and (not end_marker or builder_summary.exists()):
        raise ValueError('Expected end markers and a fresh builder summary path')
    for row, wanted in zip(rows, expected):
        if 'index' in row:
            if row.get('sha256') != wanted['sha256']:
                raise ValueError(f"Layer {row['layer']}: scheduled input digest mismatch")
            for _ in scheduled_ranges(row, wanted['bytes']):
                pass
    barrier = Barrier(len(rows), timeout=timeout_ms / 1000)
    # Keep every socket open. Start the receipt timeout only after the slowest
    # independent source has finished its schedule and enqueued its end marker.
    finish = (Barrier(len(rows), action=lambda: _wait_for_builder(builder_summary, timeout_ms))
              if builder_summary is not None else None)
    origin = []
    context = zmq.Context()

    def worker(row, wanted):
        try:
            with context.socket(zmq.PUSH) as sock:
                sock.sndhwm = hwm
                sock.sndtimeo = timeout_ms
                sock.linger = timeout_ms
                sock.immediate = 1
                getattr(sock, row['method'])(row['endpoint'])
                if not sock.poll(timeout_ms, zmq.POLLOUT):
                    raise TimeoutError(f"Layer {row['layer']}: no writable FileSink peer")
                if barrier.wait() == 0:
                    origin.append(time.monotonic_ns())
                # The second barrier gives every source the same measured start.
                barrier.wait()
                sha = hashlib.sha256()
                total = count = max_send_ns = 0
                with row['file'].open('rb') as stream:
                    for when, chunk in chunks(stream, row, wanted['bytes'], chunk_size):
                        remaining = origin[0] + int(when / (1000 * speed)) - time.monotonic_ns()
                        if remaining > 0:
                            time.sleep(remaining / 1e9)
                        before = time.monotonic_ns()
                        sock.send(chunk)
                        max_send_ns = max(max_send_ns, time.monotonic_ns() - before)
                        sha.update(chunk)
                        total += len(chunk)
                        count += 1
                if 'index' in row and row['index_sha256'] != digest(row['index']):
                    raise ValueError('Schedule changed during replay')
                if total != wanted['bytes'] or sha.hexdigest() != wanted['sha256']:
                    raise ValueError(f"Layer {row['layer']}: input changed during replay")
                if end_marker:
                    sock.send(b'')
                elapsed = time.monotonic_ns() - origin[0]
                if finish is not None:
                    try:
                        finish.wait()
                    except BrokenBarrierError:
                        # The failing worker propagates the original send or receipt error.
                        pass
                return dict(wanted, **{k: row[k] for k in ('layer', 'plane') if k in row}, chunks=count, max_send_ns=max_send_ns,
                            enqueue_elapsed_ns=elapsed)
        except BaseException:
            barrier.abort()
            if finish is not None:
                finish.abort()
            raise

    try:
        with ThreadPoolExecutor(max_workers=len(rows)) as pool:
            pending = [pool.submit(worker, row, meta) for row, meta in zip(rows, expected)]
            results = [job.result() for job in pending]
    finally:
        context.term()
    return dict(mode='data-profile' if data_only else 'opaque-after-file-header',
                chunk_bytes=chunk_size, sender_hwm=hwm, speed=speed, sources=results,
                completion=('builder_clean_input' if builder_summary is not None
                            else 'enqueued_only_verify_filesink_output'))


def validate_envelope(data, magic):
    if len(data) != ENVELOPE.size:
        raise ValueError('Incomplete FileSink envelope')
    marker, length, hlen, typ, device, run, start, stop, _ = ENVELOPE.unpack(data)
    if (marker, length, hlen, typ, device) != (magic, ENVELOPE.size, ENVELOPE.size, 0, 99):
        raise ValueError('Unexpected FileSink v1 envelope')
    return run, start, stop


def restore(sink, original, output):
    """Verify the raw FileSink body against the original before publishing it."""
    if output.exists():
        raise FileExistsError(output)
    partial = output.with_name(output.name + '.part')
    sha = hashlib.sha256()
    with sink.open('rb') as source, original.open('rb') as expected:
        head = validate_envelope(source.read(ENVELOPE.size), b'FILESNK\0')
        size = original.stat().st_size
        if sink.stat().st_size != size + 2 * ENVELOPE.size:
            raise ValueError('FileSink body size differs from original or trailer is absent')
        with partial.open('xb') as target:
            remaining = size
            while remaining:
                chunk = source.read(min(remaining, MAX_CHUNK))
                if not chunk or chunk != expected.read(len(chunk)):
                    raise ValueError(f'FileSink body differs at byte {size - remaining}')
                target.write(chunk)
                sha.update(chunk)
                remaining -= len(chunk)
            tail = validate_envelope(source.read(ENVELOPE.size), b'FILETRL\0')
            if head[:2] != tail[:2] or tail[2] < tail[1] or source.read(1) or expected.read(1):
                raise ValueError('FileSink trailer or original extent changed')
    # A hard link publishes exclusively and cannot replace another run's output.
    os.link(partial, output)
    partial.unlink()
    return dict(bytes=size, sha256=sha.hexdigest(), run=head[0])



def capture(config, output, binary, timeout):
    """Run one pinned FileSink per layer and drain before requesting STOP."""
    if not 0 < timeout < math.inf:
        raise ValueError('Invalid FileSink capture timeout')
    rows = load_sources(config)
    output.mkdir(parents=True)
    peers = []
    try:
        for row in rows:
            layer = row['layer']
            sink = (output / f'layer{layer}.dat').resolve()
            size = row['file'].stat().st_size
            method = 'bind' if row['method'] == 'connect' else 'connect'
            command = [binary, '--id', f'mxcr-layer{layer}', '--control', 'static',
                       '--transport', 'zeromq', '--multipart', 'false', '--run_number', '1',
                       '--path', str(sink), '--openmode', 'create', '--buffer-size', '1',
                       '--mq-timeout', '100',
                       '--channel-config',
                       f"name=in,type=pull,method={method},address={row['endpoint']}"]
            with (output / f'layer{layer}.log').open('xb') as log:
                proc = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT,
                                        stdin=subprocess.DEVNULL)
            peers.append((row, sink, size, proc))

        def wait_size(overhead, include_payload):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                ready = True
                for row, sink, size, proc in peers:
                    layer = row['layer']
                    if proc.poll() is not None:
                        raise RuntimeError(f'FileSink layer {layer} exited {proc.returncode}; inspect its log')
                    want = overhead + (size if include_payload else 0)
                    have = sink.stat().st_size if sink.is_file() else 0
                    if have > want:
                        raise ValueError(f'FileSink layer {layer} exceeded expected size')
                    ready &= have == want
                if ready:
                    return
                time.sleep(0.01)
            raise TimeoutError(f'FileSink did not reach expected sizes (payload={include_payload})')

        wait_size(ENVELOPE.size, False)
        (output / 'ready').touch(exist_ok=False)
        origin = time.monotonic_ns()
        wait_size(ENVELOPE.size, True)
        drain_ns = time.monotonic_ns() - origin
        for _, _, _, proc in peers:
            proc.send_signal(signal.SIGINT)
        receipts = []
        for row, sink, _, proc in peers:
            if proc.wait(timeout=timeout) != 0:
                raise RuntimeError(f'FileSink layer {row["layer"]} failed on shutdown')
            payload = restore(sink, row['file'], output / f'layer{row["layer"]}.mxcr')
            receipts.append(dict(payload, layer=row['layer']))
        result = dict(sources=receipts, ready_to_drain_ns=drain_ns)
        with (output / 'receipt.json').open('x') as stream:
            json.dump(result, stream, indent=2)
            stream.write('\n')
        return result
    finally:
        for _, _, _, proc in peers:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    transmit = commands.add_parser('send')
    transmit.add_argument('config', type=Path)
    transmit.add_argument('--chunk-size', type=int, default=65536)
    transmit.add_argument('--timeout-ms', type=int, default=10000)
    transmit.add_argument('--hwm', type=int, default=8)
    transmit.add_argument('--data-only', action='store_true')
    transmit.add_argument('--speed', type=float, default=1.)
    transmit.add_argument('--trigger-synchronized', action='store_true',
                          help='send all layers through each Periodic Trigger ID before advancing')
    transmit.add_argument('--end-marker', action='store_true',
                          help='send an empty transport message to a direct MXCR TF Builder')
    transmit.add_argument('--builder-summary', type=Path,
                          help='wait for a new local builder summary before closing the sender')
    collect = commands.add_parser('capture')
    collect.add_argument('config', type=Path)
    collect.add_argument('output', type=Path)
    collect.add_argument('--binary', default='FileSink')
    collect.add_argument('--timeout', type=float, default=30)
    extract = commands.add_parser('restore')
    extract.add_argument('sink', type=Path)
    extract.add_argument('original', type=Path)
    extract.add_argument('output', type=Path)
    args = parser.parse_args()
    try:
        if args.command == 'send':
            result = send(args.config, args.chunk_size, args.timeout_ms, args.hwm, args.data_only,
                          args.speed, end_marker=args.end_marker,
                          trigger_synchronized=args.trigger_synchronized, builder_summary=args.builder_summary)
        elif args.command == 'capture':
            result = capture(args.config, args.output, args.binary, args.timeout)
        else:
            result = restore(args.sink, args.original, args.output)
        print(json.dumps(result, indent=2))
    except Exception as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()

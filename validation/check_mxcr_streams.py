"""Capture opaque PUSH/PULL streams on independent local TCP sockets and compare bytes."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
from pathlib import Path

import zmq

from mosaixReplayer.mxcr import read_header
from mosaixReplayer.mxcr_filesink import send
from research_common import digest, write_json


def capture(sources, output, *, timeout_ms=10000, speed=1.0, chunk_size=65536):
    output.mkdir(parents=True)
    poller = zmq.Poller()
    rows = []
    receivers = {}
    paths = []
    with zmq.Context() as context, ExitStack() as stack:
        for entry in sources:
            row = dict(entry)
            source = Path(row['file']).resolve()
            layer = row['layer']
            with source.open('rb') as stream:
                row['chip'] = read_header(stream).metadata['source']['chip_name']
            receiver = stack.enter_context(context.socket(zmq.PULL))
            receiver.rcvhwm = 8
            port = receiver.bind_to_random_port('tcp://127.0.0.1')
            row.update(file=str(source), endpoint=f'tcp://127.0.0.1:{port}', method='connect')
            rows.append(row)
            target = output / f'layer{layer}.mxcr'
            stream = stack.enter_context(target.open('xb'))
            # The harness uses the reference extent to stop capturing. The PULL
            # socket receives only opaque MXCR bytes and has no schedule input.
            receivers[receiver] = (stream, source.stat().st_size)
            paths.append((source, target))
            poller.register(receiver, zmq.POLLIN)

        config = output / 'sender.json'
        write_json(config, dict(sources=rows))
        with ThreadPoolExecutor(max_workers=1) as pool:
            sender = pool.submit(send, config, chunk_size, timeout_ms, 8, False, speed)
            while receivers:
                events = poller.poll(timeout_ms)
                if not events:
                    if sender.done():
                        sender.result()
                    raise TimeoutError('No MXCR bytes arrived before the receiver timeout')
                for receiver, _ in events:
                    stream, size = receivers[receiver]
                    stream.write(receiver.recv())
                    if stream.tell() > size:
                        raise ValueError('MXCR stream exceeds reference extent')
                    if stream.tell() == size:
                        poller.unregister(receiver)
                        receivers.pop(receiver)
                        stream.close()
            receipt = sender.result()
        for source, target in paths:
            if digest(source) != digest(target):
                raise ValueError(f'{target}: captured MXCR bytes differ')
    receipt['verification'] = 'byte-identical'
    write_json(output / 'receipt.json', receipt)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--export', type=Path, help='read the sender configuration from an export')
    source.add_argument('--file', type=Path, help='one measured MXCR file for opaque replay')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--speed', type=float, default=1.0)
    parser.add_argument('--timeout-ms', type=int, default=10000)
    args = parser.parse_args()
    try:
        if args.export:
            sources = json.loads((args.export / 'manifest.json').read_text())['sources']
            for row in sources:
                for key in ('file', 'index'):
                    row[key] = str((args.export / row[key]).resolve())
        else:
            sources = [dict(layer=0, file=args.file)]
        print(json.dumps(capture(sources, args.output, speed=args.speed, timeout_ms=args.timeout_ms), indent=2))
    except (OSError, ValueError, KeyError, zmq.ZMQError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()

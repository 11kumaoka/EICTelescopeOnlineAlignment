"""Pinned Linux image only. Send a short retained Run 93 sample over local ACK v3.

The sender lives in this test. The production direct input owns the receiver,
the alignment coordinator and the PODIO checks. Use an isolated container.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
from itertools import islice
import json
from pathlib import Path
import subprocess
import time

from calibration import mosaix_run as launcher
from calibration.alignment.set_intervals import read
from research_common import REPO


def send(run, data, n, audit):
    deadline = time.monotonic() + 240
    while not (run/'ready.json').is_file():
        if time.monotonic() > deadline or (run/'termination.json').is_file():
            raise RuntimeError('Receiver did not start')
        time.sleep(0.2)
    sender = REPO/'build/step1/streaming_zeromq/MosaixMxtfSender'
    subprocess.run([sender, 'tcp://127.0.0.1:5556', '93', audit],
                   input=data + f'EOS {n}\n'.encode(), check=True, timeout=240)


def check_receiver(wire, out):
    # Include a sealed segment and a short tail. Use a full track set in
    # the separate offline loop, not as a condition on this short capture.
    with wire.open('rb') as f:
        lines = list(islice(f, 1100))
    n = len(lines)
    if n != 1100 or any(json.loads(line)['timeframe_id'] != i for i, line in enumerate(lines)):
        raise ValueError('Need the first 1100 consecutive Run 93 TFs')
    data = b''.join(lines)
    out.mkdir(parents=True, exist_ok=False)
    args = launcher.arguments(['--config', 'configs/run93.json', '--direct-mxtf', '--jobs', '1'])
    config, workflow, _ = launcher.prepare(args, out)
    saved = launcher.rc.configure(out/'run.json')
    run = out/'runs'/saved['run_id']
    commands = launcher.commands(out, run, config, workflow, policy=out/'policy.json')
    audit = out/'ack.log'
    with ThreadPoolExecutor(max_workers=1) as pool:
        task = pool.submit(send, run, data, n, audit)
        report, transport, _ = launcher.capture(out, run, config, **commands)
        task.result()
    result = launcher.verify(out, run, config, workflow, report, transport)
    stats = read(run/'set_alignment/backlog.json')
    sets = read(run/'set_alignment/progress.json')['sets']
    if (result['timeframes'] != n or stats['state'] != 'COMPLETED'
            or stats['finalized_tf'] != n or stats['pending_tf'] or stats['buffered_bytes']
            or stats['released_bytes'] != len(data)
            or [int(line.split()[0]) for line in audit.read_text().splitlines()] != list(range(n))):
        raise ValueError('Receiver coverage, ACK sequence or release mismatch')
    for row in sets:
        chunk = data[row['byte_start']:row['byte_end']]
        if hashlib.sha256(chunk).hexdigest() != row['wire_sha256']:
            raise ValueError('Input and receiver journal differ')
    print('Verified direct MXTF receiver, final replay, PODIO, ACKs and release', result)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('wire', type=Path)
    parser.add_argument('output', type=Path)
    opt = parser.parse_args()
    check_receiver(opt.wire, opt.output.resolve())

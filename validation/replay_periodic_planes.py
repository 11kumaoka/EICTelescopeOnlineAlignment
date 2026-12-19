"""Replay unmodified active-plane periodic simulation files in lockstep up to requested TF boundaries."""
from contextlib import ExitStack
import json
from pathlib import Path
import sys

import zmq

from mosaixReplayer.mxcr import TRIGGER_HEADER, HEARTBEAT_HEADER
from mosaixReplayer.mxcr_filesink import load_sources
from research_common import digest


def replay(config):
    plan = json.loads(config.read_text())
    hit = plan.get('sync_mode') == 'hit-correlation'
    rows = load_sources(config)
    assert [r['layer'] for r in rows] == plan.get('active_layers', list(range(6)))
    planes = [r['file'].read_bytes() for r in rows]
    offsets = [0] * len(rows)
    with zmq.Context() as ctx, ExitStack() as stack:
        sockets = []
        for row in rows:
            sock = stack.enter_context(ctx.socket(zmq.PUSH))
            sock.sndhwm = 4
            sock.sndtimeo = sock.linger = 240000
            sock.connect(row['endpoint'])
            sockets.append(sock)
        previous = 0
        for line in sys.stdin:
            if line.strip() == 'EOS':
                if any(pos != len(data) for pos, data in zip(offsets, planes)):
                    raise ValueError('Premature EOS')
                for sock in sockets:
                    sock.send(b'')
                print(json.dumps([digest(row['file']) for row in rows]))
                return
            stop = int(line)
            if stop <= previous:
                raise ValueError('Expected increasing TF boundary')
            # Only for mxcr_six_periodic.json: 12 windows/TF, first tick zero.
            # Include the closing trigger. Do not decode or rewrite any payload.
            window = stop * 12
            marker = (HEARTBEAT_HEADER.pack(3, 0, 0, window + 1) if hit else
                      TRIGGER_HEADER.pack(2, window & 65535, stop + 1, window + 1, 0))
            ends = []
            for data, pos in zip(planes, offsets):
                end = data.index(marker, pos) + len(marker)
                if marker in data[end:]:
                    raise ValueError('Ambiguous simulation trigger')
                ends.append(end)
            while offsets != ends:
                for i, sock in enumerate(sockets):
                    if offsets[i] < ends[i]:
                        end = min(ends[i], offsets[i] + (2048 if hit else 32768))
                        sock.send(planes[i][offsets[i]:end])
                        offsets[i] = end
            previous = stop
    raise ValueError('Missing EOS')


if __name__ == '__main__':
    replay(Path(sys.argv[1]))

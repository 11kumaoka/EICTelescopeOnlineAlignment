"""Report the controlled streaming run including alignment barriers and the initial calibration."""
from collections import Counter
import json
from math import ceil
from pathlib import Path
import sys


def distribution(ns):
    samples = sorted(ns)
    return dict(n=len(samples), **{f'p{p}_ms': samples[ceil(len(samples)*p/100)-1]/1e6
                                  for p in (50, 95, 99)})


def metrics(root):
    def read(name):
        return json.loads((root/name).read_text())

    summary = read('builder/summary.json')
    counts = read('podio.json')
    n = summary['frames']
    assert n == read('eos.json')['data_messages_emitted'] == read('eos.json')['eos_sequence']
    latency = list(map(json.loads, (root/'builder/latencies.jsonl').read_text().splitlines()))
    ack = [list(map(int, row.split())) for row in (root/'builder/acks.txt').read_text().splitlines()]
    assert [row['index'] for row in latency] == [row[0] for row in ack] == list(range(n))
    arrivals = [row['boundary_received_ns'] for row in latency]
    done = {}
    fitted = events = 0
    for line in (root/'done.txt').read_text().splitlines():
        tf, event, start, finish, tracks = map(int, line.split())
        done[tf] = max(done.get(tf, 0), finish)
        events += 1
        fitted += tracks
    assert events == counts['events'] and fitted == counts['tracks']

    # This is the pipeline backlog between Python's completed pipe writes
    # and the REQ sender receiving ACK, not a libzmq socket queue counter.
    changes = Counter(row['enqueued_ns'] for row in latency)
    changes.subtract(t for i, t in ack)
    depth = peak = 0
    for stamp in sorted(changes):
        depth += changes[stamp]
        peak = max(peak, depth)
    assert depth == 0
    elapsed = (max(summary['transport_eos_ns'], max(done.values())) - summary['first_receive_ns'])/1e9
    memory = read('memory.json')
    return dict(seconds=elapsed, tf_s=n/elapsed, physics_events_s=events/elapsed,
                track_s=fitted/elapsed, frames=n, ack=len(ack), peak_pending_ack=peak, final_pending_ack=depth,
                receive_to_ack=distribution(t-arrivals[i] for i, t in ack),
                receive_to_last_track=distribution(t-arrivals[i] for i, t in done.items()),
                rss_mib=dict(eic=memory['eic_kib']/1024, replayer=memory['replayer_kib']/1024,
                             builder=summary['builder_peak_rss_kib']/1024,
                             sender=summary['mxtf_sender_peak_rss_kib']/1024))


if __name__ == '__main__':
    print(json.dumps({path: metrics(Path(path)) for path in sys.argv[1:]}, indent=2))

"""Match ACTS alignment track chi-squares to sealed Mille batches, read-only."""
from functools import lru_cache
import hashlib
import json
import math
from threading import Lock


class TrackAudit:
    def __init__(self):
        self.lock = Lock()
        self.identity = None
        self.offset = 0
        self.pending = {}
        self.totals = {}

    def update(self, path):
        info = path.stat()
        identity = info.st_dev, info.st_ino
        if self.identity != identity or info.st_size < self.offset:
            self.identity = identity
            self.offset = 0
            self.pending.clear()
            self.totals.clear()
        if info.st_size == self.offset:
            return
        with path.open('rb') as stream:
            stream.seek(self.offset)
            while stream.tell() < info.st_size:
                line = stream.readline()
                if not line.endswith(b'\n'):
                    break  # The tracking worker is still writing this event.
                event = json.loads(line)
                for index, track in enumerate(event['alignmentTracks']):
                    key = (event['tfID'], event['eventID'], index)
                    value = track['chi2']
                    if key in self.pending or type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                        value = None
                    self.pending[key] = value
                self.offset = stream.tell()

    def match(self, root, batches):
        with self.lock:
            path = root / 'tracks.jsonl'
            if path.is_symlink() or not path.is_file():
                return
            self.update(path)
            for receipt, digest, row in batches:
                if digest not in self.totals:
                    # Receipts and the audit may arrive in either order. Never
                    # use a partial set or substitute resolved-track indices.
                    if receipt.is_symlink():
                        continue
                    raw = receipt.read_bytes()
                    if hashlib.sha256(raw).hexdigest() != digest:
                        continue
                    events = json.loads(raw)['events']
                    keys = [(e['tf_id'], e['event_number'], e['track_index']) for e in events]
                    if len(set(keys)) != len(keys) or any(self.pending.get(k) is None for k in keys):
                        continue
                    self.totals[digest] = math.fsum(self.pending.pop(k) for k in keys)
                row['chi2_sum'] = self.totals[digest]


@lru_cache(maxsize=8)
def audit_for(root):
    return TrackAudit()

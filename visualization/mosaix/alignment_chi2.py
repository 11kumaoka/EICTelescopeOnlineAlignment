"""Match ACTS alignment track chi-squares to sealed Mille batches, read-only."""
from functools import lru_cache
import hashlib
import json
import math
import os
from threading import Lock

from .journal import JournalCheckpoint


class TrackAudit:
    def __init__(self):
        self.lock = Lock()
        self.checkpoint = None
        self.offset = 0
        self.pending = {}
        self.totals = {}

    def update(self, path):
        with path.open('rb') as stream:
            info = os.fstat(stream.fileno())
            if self.checkpoint is None or self.checkpoint.restarted(stream, info):
                self.offset = 0
                self.pending.clear()
                self.totals.clear()
            elif info.st_size == self.offset:
                return
            self.checkpoint = None
            stream.seek(self.offset)
            while self.offset < info.st_size:
                line = stream.readline(info.st_size - self.offset)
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
            self.checkpoint = JournalCheckpoint(stream, info, self.offset)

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

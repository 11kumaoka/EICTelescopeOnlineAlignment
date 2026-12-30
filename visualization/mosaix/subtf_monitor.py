"""Read a single explicitly selected builder journal, never infer spans from occupancy."""
from collections import Counter, deque
import json
import os
import stat
import threading

from mosaixReplayer.subtf_windows import FORMAT, interval
from .journal import JournalCheckpoint


class WindowMonitor:
    def __init__(self, path, history=512):
        self.path = path
        self.limit = history
        self.lock = threading.Lock()
        self.reset()

    def reset(self):
        self.checkpoint = None
        self.offset = self.total = 0
        self.run = None
        self.recent = deque(maxlen=self.limit)
        self.bins = [Counter() for _ in range(6)]
        self.unknown = [0] * 6

    def add(self, row):
        mask = row['active_layer_mask']
        tf = row['timeframe_id']
        if (row['schema'] != FORMAT or type(tf) is not int or tf != self.total
                or type(mask) is not int or not 0 < mask < 64
                or row['mode'] not in ('periodic-trigger', 'hit-correlation')):
            raise ValueError('Inconsistent TF journal')
        key = {k: row[k] for k in ('run_number', 'run_id', 'active_layer_mask', 'mode')}
        if self.run is not None and self.run != key:
            raise ValueError('Mixed runs or geometry masks')
        values = [None] * 6
        seen = set()
        for layer in row['layers']:
            i = layer['layer_id']
            if type(i) is not int or not 0 <= i < 6 or not mask & (1 << i) or i in seen:
                raise ValueError('Wrong or duplicate layer')
            seen.add(i)
            n = interval(layer.get('window_begin'), layer.get('window_end'))
            if type(layer.get('n_window')) is int and n == layer['n_window']:
                values[i] = n
        for i, n in enumerate(values):
            if not mask & (1 << i):
                continue
            if n is None:
                self.unknown[i] += 1
            else:
                self.bins[i][n] += 1
        self.run = key
        self.recent.append([tf, values])
        self.total += 1

    def snapshot(self):
        if self.path is None:
            return None
        with self.lock:
            try:
                fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            except FileNotFoundError:
                self.reset()
                return None
            with os.fdopen(fd, 'rb') as stream:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError('Not a regular window log')
                if self.checkpoint is None or self.checkpoint.restarted(stream, info):
                    self.reset()
                self.checkpoint = None
                stream.seek(self.offset)
                while self.offset < info.st_size:
                    line = stream.readline(min(65537, info.st_size - self.offset))
                    if len(line) > 65536:
                        raise ValueError('Oversized window record')
                    if not line.endswith(b'\n'):
                        break
                    self.add(json.loads(line))
                    self.offset += len(line)
                self.checkpoint = JournalCheckpoint(stream, info, self.offset)
            if not self.run:
                return None
            return dict(**self.run, timeframes=self.total, history=list(self.recent),
                        distribution=[sorted(c.items()) for c in self.bins], unknown=self.unknown.copy())

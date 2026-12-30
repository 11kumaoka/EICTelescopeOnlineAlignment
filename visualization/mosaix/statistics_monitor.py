"""Incrementally read complete samples from the append-only statistics journals."""

from array import array
from functools import lru_cache
import json
import os
import re
import stat
import threading


class _Series:
    def __init__(self):
        # Keep only chart samples in memory. A byte offset per row allows exact
        # resampling at each change of stride without retaining every JSON object.
        self.offsets = array('Q')
        self.chart = {}
        self.tail = []

    def append(self, offset, row):
        if self.tail and (self.tail[-1]['final'] or row['elapsed'] <= self.tail[-1]['elapsed']):
            raise ValueError('Overlapping statistics sessions')
        if len(self.tail) == 2:
            # This sample is leaving the two-point rate window.
            n = len(self.offsets) + 1
            index = n - 3
            old = self.tail.pop(0)
            if index % (1 + n//900) == 0 and len(self.chart) < 900:
                self.chart[index] = old
        self.offsets.append(offset)
        self.tail.append(row)

    def samples(self, stream):
        n = len(self.offsets)
        # Preserve the original stride and both last points for current rates.
        points = {}
        for i in range(0, n-2, 1 + n//900):
            if i in self.chart:
                points[i] = self.chart[i]
            else:
                stream.seek(self.offsets[i])
                points[i] = json.loads(stream.readline())
        self.chart = points
        return list(points.values()) + self.tail


class _Journal:
    def __init__(self):
        self.lock = threading.Lock()
        self.reset()

    def reset(self):
        self.stamp = None
        self.offset = 0
        self.tail = b''
        self.runs = {}
        self.result = {}

    def read(self, stream):
        with self.lock:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                return {}
            identity = info.st_dev, info.st_ino
            size = info.st_size
            stamp = identity, size, info.st_mtime_ns, info.st_ctime_ns
            if self.stamp == stamp:
                return self.result
            # A replaced file, truncation or rewrite invalidates the cursor.
            # Check the previous boundary even after truncate-and-regrow.
            if self.stamp and (identity != self.stamp[0] or size <= self.stamp[1] or
                    os.pread(stream.fileno(), len(self.tail), self.offset-len(self.tail)) != self.tail):
                self.reset()
            try:
                stream.seek(self.offset)
                while self.offset < size:
                    line = stream.readline(size-self.offset)
                    if not line.endswith(b'\n'):
                        break
                    row = json.loads(line)
                    key = row['run_id'], row['run_number']
                    if key not in self.runs:
                        self.runs[key] = _Series()
                    self.runs[key].append(self.offset, row)
                    self.offset += len(line)
                n = min(4096, self.offset)
                self.tail = os.pread(stream.fileno(), n, self.offset-n)
                self.result = {key: run.samples(stream) for key, run in self.runs.items()}
                self.stamp = stamp
                return self.result
            except (OSError, ValueError, KeyError, TypeError):
                self.reset()
                raise


@lru_cache(maxsize=16)
def _journal(path):
    return _Journal()


def statistics_monitor(directories):
    runs = {}
    for directory in dict.fromkeys(directories):
        if directory.is_symlink() or not directory.is_dir():
            continue
        for path in sorted(directory.glob('statistics-*.jsonl')):
            if not re.fullmatch(r'statistics-[0-9a-fA-F-]{36}\.jsonl', path.name):
                continue
            if path.is_symlink() or not path.is_file():
                continue
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
                for key, samples in _journal(path).read(stream).items():
                    rows = runs.setdefault((path.stem, *key), [])
                    if rows and (rows[-1]['final'] or samples[0]['elapsed'] <= rows[-1]['elapsed']):
                        raise ValueError('Overlapping statistics sessions')
                    rows.extend(samples)
    return [dict(session=key[0], samples=rows) for key, rows in runs.items()]

"""Read independent compressed CKF records with the event IDs from their tracking journal."""
from collections import Counter
import json
import os
import zlib


def attempts_path(track_path):
    return track_path.with_name(track_path.name + '.attempts.zlib')


def _check(valid):
    if not valid:
        raise ValueError('Inconsistent MOSAIX CKF attempts journal')


def status_counts(diagnostics):
    counts = diagnostics.get('attemptStatusCounts')
    _check(isinstance(counts, dict) and all(type(n) is int and n > 0 for n in counts.values()))
    return counts


def _read(stream, row, expected_offset=None):
    info = row['trackingDiagnostics']
    ref = info['attemptsRef']
    _check(stream is not None and 'attempts' not in info and isinstance(ref, dict))
    offset, size, raw_size = (ref.get(key) for key in ('offset', 'size', 'rawSize'))
    _check(all(type(n) is int for n in (offset, size, raw_size))
           and offset >= 0 and 0 < size <= 65 * 1024**2 and 0 < raw_size <= 64 * 1024**2
           and (expected_offset is None or offset == expected_offset)
           and offset + size <= os.fstat(stream.fileno()).st_size)
    stream.seek(offset)
    decoder = zlib.decompressobj()
    try:
        raw = decoder.decompress(stream.read(size), raw_size + 1)
    except zlib.error as exc:
        raise ValueError('Corrupt MOSAIX CKF attempts record') from exc
    _check(len(raw) == raw_size and decoder.eof and not decoder.unused_data)
    data = json.loads(raw)
    _check(isinstance(data, dict) and isinstance(data.get('attempts'), list)
           and all(type(data.get(k)) is int and data[k] == row[k] for k in ('tfID', 'eventID')))
    counts = Counter()
    for branch in data['attempts']:
        _check(isinstance(branch, dict) and isinstance(branch.get('status'), str))
        counts[branch['status']] += 1
    _check(counts == status_counts(info))
    return data['attempts']


def with_attempts(track_path, row, checkpoint=None):
    """Resolve exactly one selected row, preserving old inline records unchanged."""
    info = row.get('trackingDiagnostics', {})
    if 'attemptsRef' not in info:
        return row
    path = attempts_path(track_path)
    _check(path.is_file() and not path.is_symlink())
    with path.open('rb') as stream:
        if checkpoint is not None:
            _check(not checkpoint.restarted(stream, os.fstat(stream.fileno())))
        return dict(row, trackingDiagnostics=dict(info, attempts=_read(stream, row)))


class AttemptVerifier:
    """Validate the entire sidecar in tracking journal order, without retaining the rows."""
    def __init__(self, track_path):
        self.path = attempts_path(track_path)
        self.stream = None

    def __enter__(self):
        _check(not self.path.is_symlink())
        if self.path.exists():
            _check(self.path.is_file())
            self.stream = self.path.open('rb')
        return self

    def check(self, row, *, restore=False):
        info = row.get('trackingDiagnostics', {})
        _check(isinstance(info, dict))
        if 'inlineOverflow' in info:
            _check(info['inlineOverflow'] is True and self.stream is not None
                   and 'attemptsRef' not in info and 'attemptStatusCounts' not in info
                   and isinstance(info.get('attempts'), list) and all(
                       isinstance(a, dict) and isinstance(a.get('status'), str) for a in info['attempts']))
            return
        ref = 'attemptsRef' in info
        _check(ref == ('attemptStatusCounts' in info) == (self.stream is not None))
        if ref:
            branches = _read(self.stream, row, self.stream.tell())
            if restore:
                info["attempts"] = branches

    def __exit__(self, exc_type, exc, tb):
        if self.stream is not None:
            with self.stream:
                if exc_type is None:
                    _check(not self.stream.read(1))

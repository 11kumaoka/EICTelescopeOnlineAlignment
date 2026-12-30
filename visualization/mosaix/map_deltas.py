"""Select complete map records from a bounded chain of live snapshot deltas."""

from io import BytesIO
import json
import os
from pathlib import Path
from sys import float_info
import re
import stat
from urllib.parse import parse_qs


_MAX_RESPONSE = 64 * 1024 * 1024
_MAX_HEADER = 256 * 1024
_MAP = re.compile(r'hit_xy_l[0-5]|corr_[xy](?:_w[012])?_(?:adj|ref|pair)[0-5]_l[0-5]')
_PAIR_SIZE = 12  # uint32 bin index, float64 cumulative content


def _check(ok):
    if not ok:
        raise ValueError("Invalid MOSAIX map delta")


def _query(path):
    route, _, query = path.partition('?')
    _check(route == '/map-delta' and len(query) <= 8192)
    params = parse_qs(query, max_num_fields=4, strict_parsing=True, keep_blank_values=True)
    _check(params.keys() == {'base', 'after', 'end', 'maps'})
    ids = [params[key][0] for key in ('base', 'after', 'end')]
    _check(all(re.fullmatch(r'[1-9][0-9]{0,19}', num) for num in ids))
    base, after, end = map(int, ids)
    _check(base <= after < end < base + 32 and end < 2**64)
    keys = params['maps'][0].split(',')
    if keys == ['all']:
        return base, after, end, None
    _check(len(set(keys)) == len(keys) <= 160 and all(_MAP.fullmatch(k) for k in keys))
    return base, after, end, keys


def _unique(items):
    obj = dict(items)
    _check(len(obj) == len(items))
    return obj


def _header(stream, base, number):
    info = os.fstat(stream.fileno())
    _check(stat.S_ISREG(info.st_mode))
    line = stream.readline(_MAX_HEADER + 1)
    _check(len(line) <= _MAX_HEADER and line.endswith(b'\n'))
    try:
        header = json.loads(line, object_pairs_hook=_unique)
    except RecursionError as error:
        raise ValueError("Invalid map delta header") from error
    _check(isinstance(header, dict) and header.keys() == {'map_base', 'snapshot_id', 'run_id', 'maps'})
    _check(type(header['map_base']) is int and header['map_base'] == base and
           type(header['snapshot_id']) is int and header['snapshot_id'] == number and
           isinstance(header['run_id'], str))
    maps = header['maps']
    _check(isinstance(maps, dict) and 0 < len(maps) <= 160)
    spans = []
    for key, row in maps.items():
        _check(_MAP.fullmatch(key) and isinstance(row, list) and len(row) == 4)
        pos, count, entries, moments = row
        _check(type(pos) is int and pos >= 0 and type(count) is int and count >= 0)
        _check(type(entries) in (int, float) and 0 <= entries < 2**53 and int(entries) == entries)
        _check(isinstance(moments, list) and len(moments) == 7 and
               all(type(v) in (float, int) and abs(v) <= float_info.max for v in moments))
        spans.append((pos, count * _PAIR_SIZE))
    # JSON object order may differ from the order of the corresponding binary blocks.
    size = 0
    for offset, length in sorted(spans):
        _check(offset == size)
        size += length
    _check(len(line) + size == info.st_size)
    return header, len(line)


def _select(stream, header, origin, keys, output):
    maps = header['maps']
    selected, chunks, size = {}, [], 0
    if keys is None:
        keys = sorted(maps, key=lambda key: maps[key][:2])
    for key in keys:
        _check(key in maps)
        offset, count, entries, moments = maps[key]
        selected[key] = [size, count, entries, moments]
        if count:
            length = count * _PAIR_SIZE
            if chunks and sum(chunks[-1]) == origin + offset:
                chunks[-1][1] += length
            else:
                chunks.append([origin + offset, length])
            size += length
    header['maps'] = selected
    line = json.dumps(header, separators=(',', ':'), allow_nan=False).encode() + b'\n'
    _check(output.tell() + len(line) + size <= _MAX_RESPONSE)
    output.write(line)
    for offset, remaining in chunks:
        stream.seek(offset)
        while remaining:
            block = stream.read(min(remaining, 1024 * 1024))
            _check(block)
            output.write(block)
            remaining -= len(block)


def delta_response(directory: Path, path: str) -> bytes:
    """Return header LF + projected body for each tick in (after, end]."""
    base, after, end, keys = _query(path)
    output = BytesIO()
    identity = None
    try:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for number in range(after + 1, end + 1):
                name = f'live_{number:06d}.bins'
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                with os.fdopen(os.open(name, flags, dir_fd=fd), 'rb') as stream:
                    header, origin = _header(stream, base, number)
                    current = header['run_id'], frozenset(header['maps'])
                    _check(identity is None or identity == current)
                    identity = current
                    _select(stream, header, origin, keys, output)
        finally:
            os.close(fd)
    except FileNotFoundError:
        raise
    except OSError as error:
        raise ValueError("Cannot read regular map delta file") from error
    return output.getvalue()

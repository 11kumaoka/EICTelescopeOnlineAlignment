"""Live child events and configured examples in both global X–Z and X–Y."""
from collections import deque
from contextlib import nullcontext
from dataclasses import dataclass
from functools import lru_cache, partial
from hashlib import sha256
from itertools import product
from pathlib import Path
import json
import os
import re
import secrets
import threading

from geometry.mosaix import Geometry, TILES, decode, load_config
from .attempts import attempts_path, with_attempts
from .fit_monitor import read, require
from .geometry_monitor import layer_pose
from .journal import JournalCheckpoint
from .tracking_monitor import no_track_stage, residual_um, saved_seeds, seed_source

LIMIT = 200
RECENT = 10
_LOCK = threading.Lock()


@dataclass(frozen=True)
class _Span:
    """Only server-generated offsets are seekable. A replay may replace a journal."""
    path: Path
    offset: int
    size: int
    checksum: bytes

    def read(self):
        require(not self.path.is_symlink() and self.path.is_file())
        with self.path.open('rb') as stream:
            return self.from_stream(stream)

    def from_stream(self, stream):
        stream.seek(self.offset)
        raw = stream.read(self.size)
        require(sha256(raw).digest() == self.checksum)
        return raw


def _span(path, offset, raw):
    return _Span(path, offset, len(raw), sha256(raw).digest())


def _entry(path, offset, line, row):
    entry = dict(source=_span(path, offset, line))
    if path.name == 'children.jsonl':
        entry.update(run=row['run'], version=row['alignmentVersion'], identity=identity(row))
    else:
        entry.update(trackCount=len(row['resolvedTracks']))
    return entry


@lru_cache(maxsize=8)
def _cursor(path, device, inode, pinned):
    # One append-only cursor per journal. Never keep a file descriptor open.
    ids = b'|'.join(str(tf).encode() for tf in sorted({tf for tf, _ in pinned}))
    return dict(rows={}, checkpoint=None, pattern=re.compile(rb'"tfID"\s*:\s*(?:' + ids + rb')\b'))


def examples(path, pinned):
    """Keep examples even if the user first opens the display after the run."""
    # Both journals have one tfID per record. The sorted children writer puts
    # it near the end, the tracks writer before the large CKF diagnostics.
    locate = bytes.rfind if path.name == 'children.jsonl' else bytes.find
    with _LOCK, path.open('rb', buffering=1024 * 1024) as stream:
        stat = os.fstat(stream.fileno())
        state = _cursor(path, stat.st_dev, stat.st_ino, pinned)
        checkpoint = state['checkpoint']
        if checkpoint and checkpoint.unchanged(stat):
            return state['rows'].copy()
        if checkpoint is None or checkpoint.restarted(stream, stat):
            offset, rows = 0, {}
        else:
            offset, rows = checkpoint.offset, state['rows'].copy()
        stream.seek(offset)
        while len(rows) < len(pinned) and offset < stat.st_size:
            line = stream.readline(stat.st_size - offset)
            if not line.endswith(b'\n'):
                break  # A live writer may still be flushing this entry.
            pos = locate(line, b'"tfID"')
            if pos >= 0 and state['pattern'].match(line, pos):
                row = json.loads(line)
                key = row['tfID'], row['eventID']
                if key in pinned:
                    rows[key] = _entry(path, offset, line, row)
            offset += len(line)
        state.update(rows=rows, checkpoint=JournalCheckpoint(stream, stat, offset))
        return rows.copy()


def recent(path):
    # Tail the two independently ordered streams without retaining their records.
    # Keep complete lines only, even when a writer appends during this read.
    rows = {}
    with path.open('rb') as stream:
        end = stream.seek(0, 2)
        floor = max(0, end - 8 * 1024 * 1024)
        # With compact diagnostics the newest 400 entries are normally <1 MiB.
        # Avoid scanning all 8 MiB on every refresh to find the oldest boundary.
        start, remaining = end, 2 * LIMIT + 1
        while start > floor and remaining:
            count = min(256 * 1024, start - floor)
            start -= count
            block = os.pread(stream.fileno(), count, start)
            n = block.count(b'\n')
            if n < remaining:
                remaining -= n
            else:
                index = len(block)
                for _ in range(remaining):
                    index = block.rfind(b'\n', 0, index)
                start += index + 1
                remaining = 0
        stream.seek(start)
        if remaining and start:
            stream.readline(end - start)
        while (offset := stream.tell()) < end:
            line = stream.readline(end - offset)
            if not line.endswith(b'\n'):
                break
            row = json.loads(line)
            key = row['tfID'], row['eventID']
            require(all(type(i) is int and i >= 0 for i in key) and key not in rows)
            rows[key] = _entry(path, offset, line, row)
    return rows


def detector(root, geometry, version):
    # Even v0 can include initial alignment corrections. Use the transforms
    # recorded for this event, never a later alignment or a fitted hit position.
    directory = root / 'mille'
    require(not directory.is_symlink())
    path = directory / f'v{version}.surfaces.json'
    if path.exists():
        positions = read(path)['positions']
        layers = [layer_pose((p for p in positions if p['layer'] == i), i)
                  for i in range(geometry.layer_count)]
        require(None not in layers)
        tiles = [layer[1] for layer in layers]
    elif version == 0 and not directory.exists():
        tiles = [[geometry.tile_pose(i, t) for t in range(TILES)] for i in range(geometry.layer_count)]
    else:
        return None

    return tiles, plane_bounds(geometry, tiles)


def plane_bounds(geometry, tiles):
    width, height, _ = geometry.tile_size_mm
    corners = [(a * width / 2, b * height / 2, 0) for a, b in product((-1, 1), repeat=2)]
    def project_bounds(layer, axis):
        # Real projected tile intervals for this geometry version, including gaps.
        limits = [[tile.apply(point)[axis] for point in corners] for tile in layer]
        intervals = [(min(values), max(values)) for values in limits]
        spans = []
        for lo, hi in sorted(intervals):
            if spans and lo <= spans[-1][1]:
                spans[-1][1] = max(hi, spans[-1][1])
            else:
                spans.append([lo, hi])
        return spans

    planes = [dict(x=sum(t.translation[0] for t in layer) / TILES,
                   spans=project_bounds(layer, 2), ySpans=project_bounds(layer, 1))
              for layer in tiles]
    return planes


def identity(child):
    # Re-splitting a TF can renumber the children. Match by the detector data,
    # including multiplicity and times, independently of geometry and ordering.
    raw = sorted(child['rawHits'])
    rec = sorted((p['cellID'], p['timeNS']) for p in child['recHits']
                 if 'cellID' in p and 'timeNS' in p)
    if not raw or len(rec) != len(child['recHits']):
        return None
    return sha256(json.dumps([raw, rec], separators=(',', ':')).encode()).hexdigest()


def project(child, fitted, geometry, tiles, seeds=None, *, pinned=()):
    raw = []
    for cell, *_ in child['rawHits']:
        layer, tile, column, row = decode(cell)
        raw.append(tiles[layer][tile].apply(geometry.pixel_local(column, row)))
    rec = child['recHits']
    require(len(rec) == len(child['hits']) == fitted.get('measurements', len(rec)))
    def cluster(i, track=None):
        require(type(i) is int and 0 <= i < len(rec))
        point = rec[i]['positionMM']
        entry = dict(index=i, layer=child['hits'][i]['layer'], position=point)
        if track is not None:
            entry['residualUm'] = residual_um(point, track['positionMM'], track['momentumGeV'])
            if 'cellID' in rec[i]:
                entry['tile'] = decode(rec[i]['cellID'])[1]
            entry['window'] = (child['hits'][i].get('nominalWindow') or {}).get('relativeWindow')
        return entry

    tracks, assigned = [], set()
    decisions = fitted.get('alignmentDecisions', [])
    for n, track in enumerate(fitted['resolvedTracks']):
        indices = track['hitIndices']
        excluded = track.get('outlierIndices', [])
        count = track.get('outliers', len(excluded))
        require(type(count) is int and count >= 0)
        if 'outlierIndices' in track:
            require(len(excluded) == count)
        require(len(track['positionMM']) == len(track['momentumGeV']) == 3)
        tracks.append(dict(position=track['positionMM'], momentum=track['momentumGeV'],
                           tileRetry=track.get('tileRetry', False),
                           chi2=track['chi2'], ndf=track['ndf'],
                           clusters=[cluster(i, track) for i in indices],
                           seed=track.get('seed'), direction=track.get('trackingDirection'),
                           alignment=decisions[n] if n < len(decisions) else None,
                           measurementChi2=track.get('measurementChi2', []),
                           outlierChi2=track.get('outlierChi2', []),
                           outlierCount=count, outlierClusters=[cluster(i, track) for i in excluded]))
        assigned.update(indices)
        assigned.update(excluded)
    diagnostics = fitted.get('trackingDiagnostics', {})
    count = diagnostics.get('seedCount')
    if count is None and seeds is not None:
        count = seeds.get(child.get('physicsEventNumber'))
    return dict(run=child['run'], tf=child['tfID'], event=child['eventID'], identity=identity(child),
                tileRetrySeeds=diagnostics.get('tileRetrySeeds', 0),
                seedCount=count, ckfCount=len(fitted['tracks']) if 'tracks' in fitted else None,
                stage=no_track_stage(fitted, count), attempts=diagnostics.get('attempts', []),
                version=child['alignmentVersion'], raw=raw, clusters=len(rec), tracks=tracks,
                example=(child['tfID'], child['eventID']) in pinned,
                otherClusters=[cluster(i) for i in range(len(rec)) if i not in assigned])


def event_monitor(root, *, compact=False):
    paths = [root / name for name in ('children.jsonl', 'tracks.jsonl', 'geometry.json')]
    if any(p.is_symlink() or not p.is_file() for p in paths):
        return None
    # Invalidate the cache when a surface snapshot is published after its event.
    directory = root / 'mille'
    require(not directory.is_symlink())
    paths.append(directory if directory.is_dir() else root)
    manifest = root / 'manifest.json'
    if manifest.is_file() and not manifest.is_symlink():
        paths.append(manifest)
    sidecar = attempts_path(paths[1])
    if sidecar.exists():
        require(not sidecar.is_symlink())
        paths.append(sidecar)
    stamps = tuple((s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
                   for s in (p.stat() for p in paths))
    live = _events(root, stamps, seed_source(root))
    final = _sidecar(root)
    if compact:
        return _event_index(root, live, final)
    # The complete legacy feed and offline export deliberately expand all rows.
    result = dict(live, events=[_load(e) for e in live['events']])
    if final is not None:
        if 'events' in final:
            final = match_events(live, final)
            final['events'] = [_load(e) for e in final['events']]
        result['final'] = final
    return result


def _sidecar(root):
    folder = root / 'set_alignment'
    if not folder.exists() or folder.is_symlink():
        return None
    try:
        path = folder / 'events.json'
        if not path.exists():
            progress = read(folder / 'progress.json')
            return {'status': 'pending' if progress['state'] == 'RUNNING' else 'unavailable'}
        stat = path.lstat()
        stamp = stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns
        return _final(path, stamp, read(root/'manifest.json')['run_id'])
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
        # A bad or stale sidecar must never prevent displaying the acquisition.
        return {'status': 'unavailable'}


def _acquisition(child_ref, fit_ref, geometry, tiles, seed_token, checkpoint, pinned, details):
    child = json.loads(child_ref.read())
    fit = json.loads(fit_ref.read())
    if details:
        fit = with_attempts(fit_ref.path, fit, checkpoint)
    seeds = saved_seeds(seed_token) if 'seedCount' not in fit.get('trackingDiagnostics', {}) else None
    return project(child, fit, geometry, tiles, seeds, pinned=pinned)


def _load(row, details=True):
    if '_project' in row:
        return row['_project'](details)
    if '_span' in row:
        event = json.loads(row['_span'].read())
        if 'acquisitionEvent' in row:
            event['acquisitionEvent'] = row['acquisitionEvent']
        return event
    return row  # An already materialized event in a standalone export.


# Only the latest list holds full recent events. Keep two generations of cheap
# locators so a request in flight can still complete after a new publication.
_INDEX_LOCK = threading.Lock()
_INDEXES = deque(maxlen=2)
_CURRENT = None


def _count(row):
    return row['trackCount'] if 'trackCount' in row else len(row['tracks'])


def split_events(live, final, token):
    """Separate heavy details after Acquisition / Final IDs have been matched."""
    details = {}

    def compact(data):
        events = data['events']
        last_track = next((e for e in reversed(events) if _count(e)), None)
        rows = []
        for i, event in enumerate(events):
            if i >= len(events) - RECENT:
                rows.append(_load(event))
                continue
            ref = f'{token}-{len(details)}'
            details[ref] = event
            if event.get('example') or event is last_track:
                row = {k: v for k, v in _load(event, False).items() if k != 'attempts'}
            else:
                row = {k: event[k] for k in ('run', 'tf', 'event', 'version', 'acquisitionEvent')
                       if k in event}
                row['trackCount'] = _count(event)
            rows.append(dict(row, detail=ref))
        return dict(data, events=rows)

    summary = compact(live)
    if final is not None:
        summary['final'] = compact(final) if 'events' in final else final
    return summary, details


def _event_index(root, live, final):
    global _CURRENT
    with _INDEX_LOCK:
        if _CURRENT:
            path, before, after, summary = _CURRENT
            if path == root and live is before and (final is after or
                    (final and 'events' not in final and final == after)):
                return summary
        matched = match_events(live, final) if final is not None and 'events' in final else final
        summary, details = split_events(live, matched, secrets.token_hex(12))
        _INDEXES.append((root, details))
        _CURRENT = root, live, final, summary
        return summary


def event_feed(root, query):
    """Live-only index and exact details. Archives keep the complete original feed."""
    if query == f'recent={RECENT}':
        return event_monitor(root, compact=True)
    match = re.fullmatch(r'detail=([0-9a-f]{24}-[0-9]{1,4})', query)
    if not match:
        raise ValueError('Invalid event query')
    key = match.group(1)
    with _INDEX_LOCK:
        row = next((details[key] for path, details in _INDEXES if path == root and key in details), None)
    if row is not None:
        try:
            return dict(detail=key, event=_load(row))
        except (OSError, ValueError):
            pass  # A replaced journal/sidecar is no longer this generation.
    return None


def _final_entry(event, span):
    return dict(run=event['run'], tf=event['tf'], event=event['event'], set=event['set'],
                version=event['version'], example=event.get('example', False),
                identity=event.get('identity'), trackCount=len(event['tracks']), _span=span)


@lru_cache(maxsize=1)
def _final(path, stamp, run_id):
    """Index both compact and pretty-printed legacy documents, one event at a time."""
    # The original file remains a valid standalone JSON document. Only its
    # byte ranges are retained; Python objects for prior events are discarded.
    require(not path.is_symlink())
    text = path.read_bytes().decode('utf-8')
    match = re.search(r'"events"\s*:\s*\[', text)
    require(match is not None)
    pos = match.end()
    offset = len(text[:pos].encode())
    decoder = json.JSONDecoder()
    rows = []
    while True:
        while text[pos].isspace():
            pos += 1
            offset += 1
        if text[pos] == ']':
            break
        if rows:
            require(text[pos] == ',')
            pos += 1
            offset += 1
            while text[pos].isspace():
                pos += 1
                offset += 1
        event, end = decoder.raw_decode(text, pos)
        require(isinstance(event, dict) and event['version'] == event['set'])
        require(all(type(event[k]) is int for k in ('run', 'tf', 'event')) and
                isinstance(event['tracks'], list) and
                (event.get('identity') is None or isinstance(event['identity'], str)))
        raw = text[pos:end].encode()
        rows.append(_final_entry(event, _span(path, offset, raw)))
        pos = end
        offset += len(raw)
    data = json.loads(text[:match.end()] + text[pos:])
    require(data['run_id'] == run_id and data['events'] == [])
    require(all(str(e['set']) in data['planes'] for e in rows))
    return dict(data, events=rows)


def match_events(live, final):
    def index(events):
        matches = {}
        for e in events:
            if e.get('identity'):
                key = e['run'], e['tf'], e['identity']
                matches[key] = e['event'] if key not in matches else None
        return matches
    before, after = index(live['events']), index(final['events'])
    rows = []
    for event in final['events']:
        key = event['run'], event['tf'], event.get('identity')
        original = before.get(key) if after.get(key) is not None else None
        rows.append(dict(event, acquisitionEvent=original))
    return dict(final, events=rows, status='ready' if rows else 'pending')


def verified_display(directory, geometry, spec, *, compact=False):
    """Use the identical child/track rows just checked against the final PODIO frames."""
    model = Geometry(geometry, pose='corrected')
    tiles = [[model.tile_pose(i, t) for t in range(TILES)] for i in range(model.layer_count)]
    pinned = frozenset(map(tuple, spec.get('exampleEvents', [])))
    rows = []
    with (directory/'children.jsonl').open('rb') as children, (directory/'tracks.jsonl').open('rb') as tracks:
        for cpos, tpos in read(directory/'display-offsets.json'):
            children.seek(cpos)
            tracks.seek(tpos)
            child, fit = json.loads(children.readline()), json.loads(tracks.readline())
            require(all(child[k] == spec[k] for k in ('sourceRunID', 'trackSetID', 'geometryHash',
                                                       'appliedCalibrationID', 'alignmentStatus')))
            require((child['tfID'], child['eventID']) == (fit['tfID'], fit['eventID']))
            require(child['originalTFID'] == spec['firstTF'] + child['tfID'])
            fit = with_attempts(directory/'tracks.jsonl', fit)
            event = project(dict(child, tfID=child['originalTFID']), fit, model, tiles, pinned=pinned)
            event.update(version=spec['trackSetID'], set=spec['trackSetID'],
                         calibration=spec['appliedCalibrationID'], setStatus=spec['alignmentStatus'])
            # The scratch directory is reclaimed before the set is published.
            # Keep just the encoded bytes while waiting for the publication lock.
            if compact:
                raw = json.dumps(event, allow_nan=False, separators=(',', ':')).encode()
                event = _final_entry(event, raw)
            rows.append(event)
    return dict(run_id=spec['sourceRunID'], cutoff=spec['ckfChi2Cut'], events=rows,
                planes={str(spec['trackSetID']): plane_bounds(model, tiles)})


def merge_display(previous, incoming):
    """One bounded cache per run, even when later sets finish first."""
    require(previous['run_id'] == incoming['run_id'] and previous['cutoff'] == incoming['cutoff'])
    rows = sorted(previous['events'] + incoming['events'], key=lambda e: (e['tf'], e['event']))
    require(len(rows) == len({(e['tf'], e['event']) for e in rows}))
    kept = [e for e in rows[:-LIMIT] if e['example']] + rows[-LIMIT:]
    planes = {**previous['planes'], **incoming['planes']}
    return dict(incoming, events=kept, planes={str(e['set']): planes[str(e['set'])] for e in kept})


def publish_display(path, previous, incoming):
    """Atomically merge verified sets without retaining their projected details."""
    merged = merge_display(previous, incoming)
    tmp = path.with_suffix('.tmp')
    header = {k: v for k, v in merged.items() if k != 'events'}
    rows = []
    require(not path.is_symlink())
    old = path.open('rb') if previous['events'] else nullcontext()
    with old as source, tmp.open('xb') as stream:
        stream.write(json.dumps(header, allow_nan=False, separators=(',', ':')).encode()[:-1])
        stream.write(b',"events":[')
        for event in merged['events']:
            if rows:
                stream.write(b',')
            if '_span' in event:
                value = event['_span']
                raw = value if isinstance(value, bytes) else value.from_stream(source)
                summary = dict(event, _span=_span(path, stream.tell(), raw))
            else:
                raw = json.dumps(event, allow_nan=False, separators=(',', ':')).encode()
                summary = _final_entry(event, _span(path, stream.tell(), raw))
            stream.write(raw)
            rows.append(summary)
        stream.write(b']}')
    tmp.replace(path)
    return dict(header, events=rows)


@lru_cache(maxsize=1)
def _events(root, stamps, seed_token):
    children = recent(root / 'children.jsonl')
    tracks = recent(root / 'tracks.jsonl')
    sidecar = attempts_path(root / 'tracks.jsonl')
    checkpoint = None
    if sidecar.exists():
        require(not sidecar.is_symlink() and sidecar.is_file())
        with sidecar.open('rb') as stream:
            info = os.fstat(stream.fileno())
            checkpoint = JournalCheckpoint(stream, info, info.st_size)
    keys = set(sorted(children.keys() & tracks.keys())[-LIMIT:])
    config = {}
    manifest = root / 'manifest.json'
    if manifest.is_file() and not manifest.is_symlink():
        try:
            config = read(manifest)['config']
        except (OSError, KeyError, TypeError, ValueError):
            pass
    cutoff = config.get('tracking', {}).get('chi2_cut_off')
    pinned = frozenset(map(tuple, config.get('monitoring', {}).get('example_events', [])))
    if pinned:
        children.update(examples(root / 'children.jsonl', pinned))
        tracks.update(examples(root / 'tracks.jsonl', pinned))
        keys.update(pinned & children.keys() & tracks.keys())
    geometry = Geometry(load_config(root / 'geometry.json'))
    transforms, planes, events = {}, {}, []
    missing = set()
    for key in sorted(keys):
        child = children[key]
        version = child['version']
        require(type(version) is int and version >= 0)
        if version in missing:
            continue
        if version not in transforms:
            data = detector(root, geometry, version)
            if data is None:
                missing.add(version)
                continue
            transforms[version], planes[version] = data
        events.append(dict(run=child['run'], tf=key[0], event=key[1], version=version,
                           identity=child['identity'], trackCount=tracks[key]['trackCount'],
                           example=key in pinned,
                           _project=partial(_acquisition, child['source'], tracks[key]['source'],
                                            geometry, transforms[version], seed_token, checkpoint, pinned)))
    return dict(planes=planes, events=events, cutoff=cutoff)

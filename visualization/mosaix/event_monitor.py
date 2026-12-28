"""Live child events and Run 93 examples in both global X–Z and X–Y."""
from functools import lru_cache
from itertools import product
import json
import os
import re
import threading

from geometry.mosaix import Geometry, LAYERS, TILES, decode, load_config
from .fit_monitor import read, require
from .geometry_monitor import layer_pose
from .tracking_monitor import no_track_stage, residual_um, saved_seeds, seed_source

LIMIT = 200
EXAMPLES = {(6371, 0), (8813, 0), (10631, 0), (50320, 0), (51286, 0),
            (42348, 1), (10339, 0), (7935, 1), (56138, 1)}
_TF = re.compile(rb'"tfID"\s*:\s*(?:' + b'|'.join(str(k).encode() for k, _ in EXAMPLES) + rb')\b')
_LOCK = threading.Lock()


@lru_cache(maxsize=8)
def _cursor(path, device, inode):
    # One append-only cursor per journal. Never keep a file descriptor open.
    return dict(offset=0, rows={})


def examples(path):
    """Keep examples even if the user first opens the display after the run."""
    with _LOCK, path.open('rb') as stream:
        stat = os.fstat(stream.fileno())
        state = _cursor(path, stat.st_dev, stat.st_ino)
        if stat.st_size < state['offset']:
            state.update(offset=0, rows={})
        stream.seek(state['offset'])
        while len(state['rows']) < len(EXAMPLES) and state['offset'] < stat.st_size:
            line = stream.readline()
            if not line.endswith(b'\n'):
                break  # A live writer may still be flushing this entry.
            if _TF.search(line):
                row = json.loads(line)
                key = row['tfID'], row['eventID']
                if key in EXAMPLES:
                    state['rows'][key] = row
            state['offset'] += len(line)
        return state['rows'].copy()


def recent(path):
    # Workers may finish out of order. Ignore the in-progress final line and
    # read extra entries on both sides of the join without scanning the run.
    with path.open('rb') as stream:
        end = stream.seek(0, 2)
        start = max(0, end - 8 * 1024 * 1024)
        stream.seek(start)
        lines = stream.read(end - start).split(b'\n')[int(start > 0):-1]
    rows = {}
    for line in lines[-2 * LIMIT:]:
        row = json.loads(line)
        key = row['tfID'], row['eventID']
        require(all(type(i) is int and i >= 0 for i in key) and key not in rows)
        rows[key] = row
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
                  for i in range(LAYERS)]
        require(None not in layers)
        tiles = [layer[1] for layer in layers]
    elif version == 0 and not directory.exists():
        tiles = [[geometry.tile_pose(i, t) for t in range(TILES)] for i in range(LAYERS)]
    else:
        return None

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
    return tiles, planes


def project(child, fitted, geometry, tiles, seeds=None):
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
    return dict(run=child['run'], tf=child['tfID'], event=child['eventID'],
                seedCount=count, ckfCount=len(fitted['tracks']) if 'tracks' in fitted else None,
                stage=no_track_stage(fitted, count), attempts=diagnostics.get('attempts', []),
                version=child['alignmentVersion'], raw=raw, clusters=len(rec), tracks=tracks,
                example=child['run'] == 93 and (child['tfID'], child['eventID']) in EXAMPLES,
                otherClusters=[cluster(i) for i in range(len(rec)) if i not in assigned])


def event_monitor(root):
    paths = [root / name for name in ('children.jsonl', 'tracks.jsonl', 'geometry.json')]
    if any(p.is_symlink() or not p.is_file() for p in paths):
        return None
    # Invalidate the cache when a surface snapshot is published after its event.
    directory = root / 'mille'
    require(not directory.is_symlink())
    paths.append(directory if directory.is_dir() else root)
    stamps = tuple((s.st_ino, s.st_size, s.st_mtime_ns) for s in map(lambda p: p.stat(), paths))
    return _events(root, stamps, seed_source(root))


@lru_cache(maxsize=2)
def _events(root, stamps, seed_token):
    seeds = saved_seeds(seed_token)
    children = recent(root / 'children.jsonl')
    tracks = recent(root / 'tracks.jsonl')
    keys = set(sorted(children.keys() & tracks.keys())[-LIMIT:])
    if any(child.get('run') == 93 for child in children.values()):
        children.update(examples(root / 'children.jsonl'))
        tracks.update(examples(root / 'tracks.jsonl'))
        keys.update(k for k in EXAMPLES & children.keys() & tracks.keys() if children[k]['run'] == 93)
    geometry = Geometry(load_config(root / 'geometry.json'))
    transforms, planes, events = {}, {}, []
    missing = set()
    for key in sorted(keys):
        child = children[key]
        version = child['alignmentVersion']
        require(type(version) is int and version >= 0)
        if version in missing:
            continue
        if version not in transforms:
            data = detector(root, geometry, version)
            if data is None:
                missing.add(version)
                continue
            transforms[version], planes[version] = data
        events.append(project(child, tracks[key], geometry, transforms[version], seeds))
    cutoff = None
    manifest = root / 'manifest.json'
    if manifest.is_file() and not manifest.is_symlink():
        try:
            cutoff = read(manifest)['config']['tracking']['chi2_cut_off']
        except (OSError, KeyError, TypeError, ValueError):
            pass
    return dict(planes=planes, events=events, cutoff=cutoff)

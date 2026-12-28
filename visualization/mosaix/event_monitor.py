"""Read a bounded tail of the two child-event journals for the X–Z view."""
from functools import lru_cache
from itertools import product
import json

from geometry.mosaix import Geometry, LAYERS, TILES, decode, load_config
from .fit_monitor import read, require
from .geometry_monitor import layer_pose

LIMIT = 200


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
    planes = []
    for layer in tiles:
        # Merge overlapping tile projections, retaining the gap between banks.
        intervals = []
        for tile in layer:
            z = [tile.apply(point)[2] for point in corners]
            intervals.append((min(z), max(z)))
        spans = []
        for lo, hi in sorted(intervals):
            if spans and lo <= spans[-1][1]:
                spans[-1][1] = max(hi, spans[-1][1])
            else:
                spans.append([lo, hi])
        planes.append(dict(x=sum(t.translation[0] for t in layer) / TILES, spans=spans))
    return tiles, planes


def project(child, fitted, geometry, tiles):
    raw = []
    for cell, *_ in child['rawHits']:
        layer, tile, column, row = decode(cell)
        raw.append(tiles[layer][tile].apply(geometry.pixel_local(column, row)))
    rec = child['recHits']
    require(len(rec) == len(child['hits']) == fitted.get('measurements', len(rec)))
    tracks = []
    for track in fitted['resolvedTracks']:
        indices = track['hitIndices']
        require(all(type(i) is int and 0 <= i < len(rec) for i in indices))
        require(len(track['positionMM']) == len(track['momentumGeV']) == 3)
        tracks.append(dict(position=track['positionMM'], momentum=track['momentumGeV'],
                           chi2=track['chi2'], ndf=track['ndf'],
                           clusters=[dict(index=i, layer=child['hits'][i]['layer'],
                                          position=rec[i]['positionMM']) for i in indices]))
    return dict(run=child['run'], tf=child['tfID'], event=child['eventID'],
                version=child['alignmentVersion'], raw=raw, clusters=len(rec), tracks=tracks)


def event_monitor(root):
    paths = [root / name for name in ('children.jsonl', 'tracks.jsonl', 'geometry.json')]
    if any(p.is_symlink() or not p.is_file() for p in paths):
        return None
    # Invalidate the cache when a surface snapshot is published after its event.
    directory = root / 'mille'
    require(not directory.is_symlink())
    paths.append(directory if directory.is_dir() else root)
    stamps = tuple((s.st_ino, s.st_size, s.st_mtime_ns) for s in map(lambda p: p.stat(), paths))
    return _events(root, stamps)


@lru_cache(maxsize=2)
def _events(root, stamps):
    children = recent(root / 'children.jsonl')
    tracks = recent(root / 'tracks.jsonl')
    geometry = Geometry(load_config(root / 'geometry.json'))
    transforms, planes, events = {}, {}, []
    missing = set()
    for key in sorted(children.keys() & tracks.keys())[-LIMIT:]:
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
        events.append(project(child, tracks[key], geometry, transforms[version]))
    return dict(planes=planes, events=events)

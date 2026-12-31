"""Project published MOSAIX geometry states onto global layer-centre displacements."""
from datetime import datetime, timezone
from functools import lru_cache
import math

from geometry.mosaix.cellid import encode, LAYERS, TILES
from geometry.transforms import RigidTransform, matvec, multiply, rotation_log, transpose
from .fit_monitor import files, read, require

MISSING = (None,) * LAYERS


def layer_pose(positions, layer):
    """Keep all tile frames so a relative motion can be checked for rigidity."""
    tiles = {}
    for p in positions:
        tile = p['tile']
        if tile in tiles or p['volume'] != encode(layer, tile, 0, 0):
            return None
        m = p['transform']
        if len(m) != 4 or any(len(row) != 4 for row in m) or m[3] != [0, 0, 0, 1]:
            return None
        pose = RigidTransform([row[:3] for row in m[:3]], [row[3] for row in m[:3]])
        if 'center_mm' in p and not (math.dist(pose.translation, p['center_mm']) <= 1e-9):
            return None
        tiles[tile] = pose
    if len(tiles) != TILES:
        return None
    center = tuple(math.fsum(t.translation[k] for t in tiles.values()) / TILES for k in range(3))
    return center, tuple(tiles[i] for i in range(TILES))


@lru_cache(maxsize=256)
def snapshot(path, digest, stamp):
    doc = read(path)
    if not digest or doc.get('snapshot_sha256') != digest:
        return MISSING
    poses = []
    count = (len(doc.get("positions", ())) + TILES - 1) // TILES
    for layer in range(count if 4 <= count <= 7 else LAYERS):
        try:
            poses.append(layer_pose((p for p in doc['positions'] if p['layer'] == layer), layer))
        except (KeyError, TypeError, ValueError, OverflowError):
            poses.append(None)
    return tuple(poses)


def load_snapshot(directory, state):
    path = directory / f"v{state['version']}.surfaces.json"
    try:
        info = path.lstat()
        return snapshot(path, state.get('snapshot_sha256'), (info.st_ino, info.st_mtime_ns, info.st_size))
    except (OSError, ValueError, TypeError, AttributeError):
        # The mailbox publication can precede the first child in this geometry.
        return MISSING


def difference(a, b):
    return tuple(x-y for x, y in zip(a, b))


def motion(before, after):
    """Return [X,Y,Z,Rx,Ry,Rz] in µm and mrad, or null for an unknown layer."""
    if before is None or after is None:
        return None
    c0, old = before
    c1, new = after
    # A tile's own local axes cancel in R_new R_old^T. Validate the same
    # global rotation and the centre-relative lever arm for every tile.
    q = multiply(new[0].rotation, transpose(old[0].rotation))
    for a, b in zip(old, new):
        predicted = matvec(q, difference(a.translation, c0))
        if math.dist(predicted, difference(b.translation, c1)) > 1e-8:
            return None
        if any(math.dist(r, s) > 1e-10 for r, s in zip(multiply(q, a.rotation), b.rotation)):
            return None
    return [x * 1000 for x in (*difference(c1, c0), *rotation_log(q))]


def restore_match(target, actual):
    """Check the restored poses themselves. Snapshot hashes include the version."""
    if len(target) != len(actual) or None in target or None in actual:
        return None
    for (_, old), (_, new) in zip(target, actual):
        for a, b in zip(old, new):
            if math.dist(a.translation, b.translation) > 1e-8 or any(
                    math.dist(r, s) > 1e-10 for r, s in zip(a.rotation, b.rotation)):
                return False
    return True


def history(root):
    directory = root/'mille'
    require(not directory.is_symlink())
    states = {}
    for path in files(root/'mailbox', r'v\d+\.json'):
        state = read(path)
        v = state['version']
        require(type(v) is int and v >= 0 and path.name == f'v{v}.json')
        if v == 0 or state.get('applied') is True:
            states[v] = state
    if not states:
        return None
    first = states[min(states)]
    poses = {}
    rows = []
    for v, state in sorted(states.items()):
        require(all(state[k] == first[k] for k in ('run_id', 'run_number', 'identity')))
        poses[v] = load_snapshot(directory, state)
        parent = state.get('parent_version')
        restored = state.get('restore_version')
        missing = (None,) * len(poses[v])
        before = missing
        original = poses.get(0, missing)
        if len(original) != len(poses[v]):
            original = missing
        if (parent in poses and parent < v and len(poses[parent]) == len(poses[v]) and
                states[parent].get('snapshot_sha256') == state.get('parent_snapshot_sha256')):
            before = poses[parent]
        matched = None
        if (restored in poses and restored < v and
                states[restored].get('snapshot_sha256') == state.get('restore_snapshot_sha256')):
            matched = restore_match(poses[restored], poses[v])
        stamp = state.get('applied_unix_ns')
        utc = None
        if stamp is not None:
            utc = datetime.fromtimestamp(stamp // 10**9, timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
            utc += f'.{stamp % 10**9 // 10**6:03d}'
        # Published versions alone define the timeline. A fit is only provenance.
        rows.append(dict(version=v, parent=parent, restore=restored, restore_match=matched,
                         batch_id=state.get('fit_id') if restored is None else None,
                         source=state.get('schema'), time_utc=utc, sequence=state.get('first_sequence'),
                         applied=list(map(motion, before, poses[v])),
                         cumulative=list(map(motion, original, poses[v]))))
    return dict(id=first['run_id'], number=first['run_number'], updates=rows)


def geometry_monitor(roots):
    runs = []
    for root in roots:
        run = history(root)
        if run:
            require(all((r['id'], r['number']) != (run['id'], run['number']) for r in runs))
            runs.append(run)
    return dict(enabled=bool(roots), runs=runs)

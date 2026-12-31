"""Read-only projection of MOSAIX live batch files. No ROOT or reconstruction imports."""
from functools import lru_cache
import hashlib
import json
import math
import re

from .alignment_chi2 import audit_for


def require(condition):
    if not condition:
        raise ValueError('Inconsistent MOSAIX batch data')


def files(directory, pattern):
    if directory.exists():
        require(not directory.is_symlink())
        for path in directory.iterdir():
            if re.fullmatch(pattern, path.name):
                yield path


def contents(path):
    require(not path.is_symlink() and path.is_file())
    return path.read_bytes()


def read(path):
    return json.loads(contents(path))


@lru_cache(maxsize=512)
def receipt(path, stamp):
    # Sealed receipts are immutable. Cache only their headers, never the track lists.
    raw = contents(path)
    m = json.loads(raw)
    events = m.pop('events')
    require(len(events) == m['accepted_tracks'] and
            all(e['version'] == m['version'] and e['run_number'] == m['run_number']
                and e['record'] == i for i, e in enumerate(events)))
    m['receipt_sha256'] = hashlib.sha256(raw).hexdigest()
    return m


def parameters(estimates):
    scales = {'mm': ('µm', 1000), 'rad': ('mrad', 1000), 'mrad': ('mrad', 1),
              'µm': ('µm', 1), 'um': ('µm', 1), 'μm': ('µm', 1)}
    values = []
    seen = set()
    for e in estimates:
        unit, scale = scales[e['unit']]
        axis = e.get('parameter') or e['axis']
        require(isinstance(axis, str) and axis)
        if unit == 'mrad' and axis.upper() in ('X', 'Y', 'Z'):
            axis = 'R' + axis.lower()
        if unit == 'µm' and axis.upper() in ('X', 'Y', 'Z'):
            axis = axis.upper()
        if axis.upper() in ('RX', 'RY', 'RZ'):
            axis = 'R' + axis[-1].lower()
        if axis in ('X', 'Y', 'Z', 'Rx', 'Ry', 'Rz'):
            require((unit == 'mrad') == axis.startswith('R'))
        key = e['layer'], axis
        require(key not in seen and type(e['layer']) is int and e['layer'] in range(7) and
                math.isfinite(e['value']) and math.isfinite(e['error']) and e['error'] >= 0)
        seen.add(key)
        values.append(dict(layer=e['layer'], parameter=axis, unit=unit,
                           value=e['value'] * scale, error=e['error'] * scale))
    return values


def online_state(root, run_id, number):
    """Read only the status fields published by the measured alignment worker."""
    path = root/'online_alignment.json'
    if not path.exists():
        return None
    state = read(path)
    require(state.get('run_id', run_id) == run_id and state.get('run_number', number) == number)
    keys = ('state', 'reason', 'version', 'updates', 'rollbacks')
    require(isinstance(state.get('reason'), str) and isinstance(state.get('state'), str))
    require(all(type(state[k]) is int and state[k] >= 0 for k in keys[2:]))
    require(type(state.get('closed', False)) is bool)
    return dict(closed=state.get('closed', False), **{k: state[k] for k in keys})


def failed_reconstruction(root, run_id, number):
    """Only a matching terminal supervisor record can identify an interrupted run."""
    path = root/'state.json'
    if not path.exists():
        return False
    state = read(path)
    return (isinstance(state, dict) and state.get('run_id') == run_id and
            state.get('run_number') == number and state.get('state') == 'failed' and
            state.get('reason') == 'eicrecon_failed' and bool(state.get('ended_at')) and
            type(state.get('exit_code')) is int and state['exit_code'] != 0)


class UnaccountedTracks(ValueError):
    """Resolved tracks with neither a committed record nor a rejection."""


def selection_counts(stats):
    rejected = stats.get('rejected')
    if rejected is None:
        return None  # Legacy statistics omitted the breakdown.
    accepted, total = stats['accepted_tracks'], stats['resolved_tracks']
    require(isinstance(rejected, dict) and
            all(type(n) is int and n >= 0 for n in (accepted, total, *rejected.values())))
    missing = total - accepted - sum(rejected.values())
    if missing > 0:
        raise UnaccountedTracks(missing)
    require(missing == 0)
    return dict(accepted=accepted, resolved=total, rejected=rejected)


def batch(m, job, applied):
    v, n, size = m['version'], m['batch_sequence'], m['batch_size']
    full = m['pede_eligible']
    count = m['accepted_tracks']
    require(type(size) is int and type(count) is int and type(full) is bool and
            0 < count <= size and full == (count == size))
    row = dict(id=m['fit_id'], sequence=n, count=count, complete=full,
               status='pending' if full else 'incomplete', output=None, estimates=[])
    timing = {'track_limit', 'max_set_windows', 'first_window', 'last_window', 'close_reason'}
    if not timing.isdisjoint(m):
        require(timing.issubset(m))
        limit, windows = m['track_limit'], m['max_set_windows']
        first, last = m['first_window'], m['last_window']
        require(all(type(k) is int and 0 <= k < 2**64 for k in (limit, windows, first, last))
                and 0 <= last - first < windows and size <= limit and (full or size == limit)
                and m['close_reason'] == ('end' if not full else 'count' if count == limit else 'time'))
        row.update(first_window=first, last_window=last, close_reason=m['close_reason'])
    result = job/'result.json'
    require(not job.parent.is_symlink() and not job.is_symlink())
    if full and result.exists():
        raw = contents(result)
        r = json.loads(raw)
        require(all(r[key] == m[key] for key in ('run_id', 'run_number', 'identity', 'parent_version',
                    'batch_sequence', 'accepted_tracks', 'snapshot_sha256', 'fit_id',
                    'receipt_sha256', 'binary_sha256')))
        require(r['status'] in ('running', 'fitted', 'fitted_with_warnings', 'failed'))
        row['status'] = 'fitting' if r['status'] == 'running' else r['status']
        if r['status'] == 'failed' and r.get('failure_kind') == 'rank_deficient':
            row.update(failure_kind='rank_deficient',
                       warning='Insufficient independent measurements to solve this geometry')
        if r['status'] in ('fitted', 'fitted_with_warnings'):
            row['estimates'] = parameters(r['estimates'])
            if isinstance(r.get('warning'), str):
                row['warning'] = r['warning']
        quality = job/'quality'/'decision.json'
        require(not quality.parent.is_symlink())
        if quality.exists():
            evidence = read(quality)
            # Older simulation approvals have a different schema.
            if 'training_sha256' in evidence:
                decision = evidence['decision']
                require(evidence['training_sha256'] == m['receipt_sha256']
                        and evidence['training_version'] == v and evidence['training_batch'] == n
                        and evidence['run_id'] == m['run_id'] and evidence['snapshot_sha256'] == m['snapshot_sha256']
                        and decision['status'] == evidence['status'] and isinstance(decision['reason'], str))
                row['quality'] = dict(status=decision['status'], reason=decision['reason'],
                                      holdout=evidence['holdout_batch'])
        if applied:
            require(row['estimates'] and applied['parent_version'] == v and
                    applied['parent_snapshot_sha256'] == m['snapshot_sha256'] and
                    applied['result_sha256'] == hashlib.sha256(raw).hexdigest())
            row['output'] = applied['version']
    else:
        require(not applied)
    return row


def run_data(root, *, include_chi2=True):
    directory, box = root/'mille', root/'mailbox'
    jobs = box/'jobs' if box.exists() else root/'jobs'
    require(not directory.is_symlink() and not box.is_symlink())
    history, applied, groups = {}, {}, {}
    batches = []
    identity = None

    def identify(doc):
        nonlocal identity
        key = doc['run_id'], doc['run_number'], doc['identity']
        if identity is None:
            identity = key
        require(identity == key)

    for path in files(box, r'v\d+\.json'):
        state = read(path)
        identify(state)
        v = state['version']
        require(path.name == f'v{v}.json')
        history[v] = state
        if state.get('applied') and 'fit_id' in state and 'restore_version' not in state:
            require(state['fit_id'] not in applied)
            applied[state['fit_id']] = state

    def group(v, size, snapshot, windows):
        if v in history:
            require(history[v]['snapshot_sha256'] == snapshot)
        g = groups.setdefault(v, dict(version=v, size=size, snapshot=snapshot, rows={}))
        require(g['snapshot'] == snapshot and g['size'] == size and type(size) is int and size > 0)
        # A timed receipt carries the actual count in batch_size. A stats
        # snapshot may omit the time limit, but must agree when present.
        if windows is not None:
            require(type(windows) is int and windows > 0 and
                    g.setdefault('max_set_windows', windows) == windows)
        return g['rows']

    # Read stats first. A receipt published during the scan supersedes its collecting row.
    stats = [read(p) for p in files(directory, r'v\d+\.stats\.json')]
    for path in files(directory, r'v\d+-batch-\d+\.(?:incomplete|complete)\.json'):
        info = path.stat()
        m = receipt(path, (info.st_ino, info.st_mtime_ns, info.st_size))
        identify(m)
        v, n = m['version'], m['batch_sequence']
        stem = f'v{v}-batch-{n}'
        suffix = 'complete' if m['pede_eligible'] else 'incomplete'
        require(type(n) is int and n >= 0 and type(v) is int and v >= 0 and
                path.name == f'{stem}.{suffix}.json' and v == m['parent_version'])
        rows = group(v, m.get('track_limit', m['batch_size']), m['snapshot_sha256'],
                     m.get('max_set_windows'))
        require(n not in rows)
        rows[n] = batch(m, jobs/stem, applied.get(m['fit_id']))
        if m['pede_eligible']:
            batches.append((path, m['receipt_sha256'], rows[n]))
    # A standalone worker has no mailbox. Before the first sealed batch,
    # the source ready file supplies the run ID for the collecting row.
    if not identity and stats and (root/'ready.json').exists():
        identity = read(root/'ready.json')['run_id'], stats[0]['run_number'], None
    if not identity:
        return None
    run_id, number, _ = identity
    failed = failed_reconstruction(root, run_id, number)
    for s in stats:
        v, n = s['version'], s['batch_sequence']
        require(s['run_number'] == number and type(v) is int and v >= 0)
        snapshot = read(directory/f'v{v}.surfaces.json')['snapshot_sha256']
        rows = group(v, s['batch_size'], snapshot, s.get('max_set_windows'))
        require(type(n) is int and n >= 0 and type(s['batch_tracks']) is int and
                0 <= s['batch_tracks'] < s['batch_size'])
        if 'max_set_windows' in groups[v]:
            # Stats may predate a newly published receipt. Only compare the
            # sealed prefix represented by this stats snapshot.
            require(n <= len(rows) and all(i in rows and rows[i]['complete'] for i in range(n))
                    and s['accepted_tracks'] == sum(rows[i]['count'] for i in range(n)) + s['batch_tracks'])
        try:
            groups[v]['selection'] = selection_counts(s)
        except UnaccountedTracks as error:
            # MosaixMille counts resolved tracks before writing their records. A
            # fatal exception can interrupt this step. Never infer a rejection.
            require(failed and s['eos'] is False and n not in rows and
                    ('max_set_windows' in groups[v] or
                     s['accepted_tracks'] == n * s['batch_size'] + s['batch_tracks']))
            groups[v].update(selection=None, selection_warning=dict(
                code='interrupted_selection', unaccounted_tracks=error.args[0]))
        if n not in rows and not s['eos'] and (s['batch_tracks'] or not rows):
            # Same compact JSON array as MosaixMille::seal, before the receipt exists.
            raw = json.dumps([run_id, number, snapshot, n], ensure_ascii=False, separators=(',', ':'))
            rows[n] = dict(id=hashlib.sha256(raw.encode()).hexdigest(), sequence=n,
                           count=s['batch_tracks'], complete=False, status='incomplete' if failed else 'collecting',
                           estimates=[], output=None)
    if not groups:
        return None
    if batches and include_chi2:
        try:
            audit_for(root).match(root, batches)
        except (OSError, ValueError, KeyError, TypeError, OverflowError):
            # Older runs may lack the track audit. Keep fit results usable.
            pass
    surfaces = read(directory/'surfaces.json')
    fixed = sorted({p['layer'] for p in surfaces if not p['labels']})
    ids = set()
    for g in groups.values():
        units = {}
        for row in g['rows'].values():
            require(row['id'] not in ids)
            ids.add(row['id'])
            for e in row['estimates']:
                require(e['layer'] not in fixed and units.setdefault(e['parameter'], e['unit']) == e['unit'])
        g['rows'] = [g['rows'][n] for n in sorted(g['rows'])]
        end = 0
        for index, row in enumerate(g['rows']):
            if 'max_set_windows' in g:
                require(row['sequence'] == index and (row['complete'] or index == len(g['rows']) - 1)
                        and (not row['complete'] or 'close_reason' in row))
                end += row['count']
            else:
                end = row['sequence'] * g['size'] + row['count']
            row['end'] = end
    return dict(id=run_id, number=number, fixed=fixed, online=online_state(root, run_id, number),
                versions=[groups[v] for v in sorted(groups)])


def monitor(roots, *, include_chi2=True):
    runs = []
    for root in roots:
        data = run_data(root, include_chi2=include_chi2)
        if data:
            require(all((r['id'], r['number']) != (data['id'], data['number']) for r in runs))
            runs.append(data)
    return dict(enabled=bool(roots), runs=runs)

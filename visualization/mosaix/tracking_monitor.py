"""Append-only per-geometry diagnostics for the complete MOSAIX tracking journals."""
from bisect import bisect_right
from collections import Counter
from copy import deepcopy
from functools import lru_cache
import json
import math
import os
import threading

from geometry.mosaix import LAYERS, MAX_LAYERS, MIN_LAYERS
from .attempts import status_counts
from .fit_monitor import require
from .journal import JournalCheckpoint


# Outer bins include the tails. Keep the chi2 cut visible at 15 in the nominal run.
EDGES = dict(chi2=[1, 3, 5, 10, 15, 20, 30, 50, 100, 300, 1000],
             dy=[-200, -100, -75, -50, -25, -10, 0, 10, 25, 50, 75, 100, 200],
             radius=[10, 20, 30, 40, 50, 75, 100, 150, 200, 500, 1000])
EDGES['dz'] = EDGES['dy']


def residual_um(point, origin, momentum):
    """Difference from the *displayed line*, not the local CKF innovation."""
    if momentum[0] == 0:
        return None
    step = (point[0]-origin[0])/momentum[0]
    return [1000*(point[i]-origin[i]-step*momentum[i]) for i in (1, 2)]


@lru_cache(maxsize=2)
def saved_seeds(source):
    """Optional compatibility for old, completed runs without CKF diagnostics."""
    if source is None:
        return None
    path, _, expected = source
    try:
        import awkward as ak
        import uproot
        with uproot.open(path) as f:
            events = f['events']
            if events.num_entries != expected:
                return None
            numbers = ak.to_list(ak.flatten(events['EventHeader.eventNumber'].array()))
            counts = ak.to_list(ak.num(events['MosaixSeeds.hits_begin'].array()))
        if len(counts) != expected or sorted(numbers) != list(range(expected)):
            return None
        return dict(zip(numbers, counts))
    except Exception:
        # ROOT is an optional enhancement. Never block a journal-only monitor.
        return None


def seed_source(root):
    proof, data = root/'verification.json', root/'reconstructed.root'
    if any(p.is_symlink() or not p.is_file() for p in (proof, data)):
        return None
    try:
        meta = json.loads(proof.read_bytes())
        if (meta.get('run_id') == root.name and meta.get('podio_verified') is True
                and meta.get('passed') is True and meta.get('events') == meta.get('root_events')):
            st = data.stat()
            return data, (st.st_ino, st.st_size, st.st_mtime_ns), meta['events']
    except (OSError, KeyError, AttributeError, ValueError):
        return None


def no_track_stage(row, seed_count=None):
    if row['resolvedTracks']:
        return None
    if row.get('tracks'):
        return 'ambiguity'
    diagnostics = row.get('trackingDiagnostics', {})
    seed_count = diagnostics.get('seedCount', seed_count)
    if seed_count == 0:
        return 'noSeed'
    if seed_count:
        return 'ckf'
    return 'seedOrCkf' if 'tracks' in row else 'unknown'


def _bins():
    return dict(n=0, **{name: [0]*(len(edges)+1) for name, edges in EDGES.items()})


def _group(layer_count=LAYERS):
    return dict(events=0, tracks=0, noTrack=Counter(), withOutliers=0, missingIds=0,
                decisions=Counter(), acceptedWithOutliers=0, attempts=Counter(),
                layers=[dict(used=_bins(), outlier=_bins()) for _ in range(layer_count)])


def _record(group, hits, row, seed_count):
    group['events'] += 1
    stage = no_track_stage(row, seed_count)
    if stage:
        group['noTrack'][stage] += 1
        diagnostics = row.get('trackingDiagnostics', {})
        if 'attemptStatusCounts' in diagnostics or 'attemptsRef' in diagnostics:
            group['attempts'].update(status_counts(diagnostics))
        else:
            for attempt in diagnostics.get('attempts', []):
                group['attempts'][attempt['status']] += 1
        return
    decisions = row.get('alignmentDecisions', [])
    for n, track in enumerate(row['resolvedTracks']):
        group['tracks'] += 1
        decision = decisions[n] if n < len(decisions) else 'unavailable'
        group['decisions'][decision] += 1
        excluded = track.get('outlierIndices', [])
        outliers = track.get('outliers', len(excluded))
        require(outliers >= len(excluded))
        group['missingIds'] += outliers-len(excluded)
        if outliers:
            group['withOutliers'] += 1
            group['acceptedWithOutliers'] += decision == 'accepted'
        for name, ids, chi2 in [('used', track['hitIndices'], track.get('measurementChi2', [])),
                                ('outlier', excluded, track.get('outlierChi2', []))]:
            for k, index in enumerate(ids):
                require(0 <= index < len(hits))
                layer, point = hits[index]
                require(0 <= layer < len(group['layers']))
                hist = group['layers'][layer][name]
                hist['n'] += 1
                if k < len(chi2) and chi2[k] is not None:
                    hist['chi2'][bisect_right(EDGES['chi2'], chi2[k])] += 1
                delta = residual_um(point, track['positionMM'], track['momentumGeV'])
                if delta is not None:
                    for metric, val in zip(('dy', 'dz', 'radius'), [*delta, math.hypot(*delta)]):
                        hist[metric][bisect_right(EDGES[metric], val)] += 1


class _JournalPair:
    """Workers write each side in different order, so join by key, never by row."""
    def __init__(self, layer_count=LAYERS):
        self.layer_count = layer_count
        self.lock = threading.Lock()
        self.reset()

    def reset(self):
        self.offsets = [0, 0]
        self.checkpoints = [None, None]
        self.waiting = [{}, {}]
        self.versions = {}
        self.needs_root = False
        self.source = None

    def consume(self, side, row):
        key = row['tfID'], row['eventID']
        require(key not in self.waiting[side])
        if side == 0:
            # Drop raw hits and auxiliary metadata before buffering.
            require(len(row['hits']) == len(row['recHits']))
            hits = [(h['layer'], r['positionMM']) for h, r in zip(row['hits'], row['recHits'])]
            row = (row['alignmentVersion'], row.get('physicsEventNumber'), hits)
        else:
            # The old inline format can have thousands of states per event.
            # Only the status totals matter while waiting for its child row.
            diagnostics = row.get('trackingDiagnostics', {})
            if 'attempts' in diagnostics:
                branches = diagnostics.pop('attempts')
                if not row['resolvedTracks']:
                    diagnostics['attemptStatusCounts'] = Counter(branch['status'] for branch in branches)
        partner = self.waiting[1-side].pop(key, None)
        if partner is None:
            self.waiting[side][key] = row
            return
        (version, number, hits), fitted = (partner, row) if side else (row, partner)
        seed_count = None
        if number is not None and 'seedCount' not in fitted.get('trackingDiagnostics', {}):
            self.needs_root = True
            seeds = saved_seeds(self.source)
            if seeds is not None:
                seed_count = seeds.get(number)
        if version not in self.versions:
            self.versions[version] = _group(self.layer_count)
        _record(self.versions[version], hits, fitted, seed_count)

    def update(self, streams, source, byte_budget):
        with self.lock:
            stats = [os.fstat(stream.fileno()) for stream in streams]
            # A restart on either side invalidates the entire joined history.
            # Only journals predating CKF seed counts need a second pass when
            # the verified PODIO file appears. New runs keep their live cursor.
            if (self.needs_root and self.source != source) or any(
                    check and check.restarted(stream, info)
                    for check, stream, info in zip(self.checkpoints, streams, stats)):
                self.reset()
            self.source = source
            for stream, offset in zip(streams, self.offsets):
                stream.seek(offset)
            try:
                active = [True, True]
                consumed = 0
                while any(active) and (byte_budget is None or consumed < byte_budget):
                    for i, stream in enumerate(streams):
                        if not active[i]:
                            continue
                        left = stats[i].st_size-self.offsets[i]
                        # Limit the lead of either stream if the other stalls.
                        if left <= 0 or len(self.waiting[i]) >= 4096:
                            active[i] = False
                            continue
                        line = stream.readline(left)
                        if not line.endswith(b'\n'):
                            active[i] = False
                            continue
                        self.consume(i, json.loads(line))
                        self.offsets[i] += len(line)
                        consumed += len(line)
                self.checkpoints = [JournalCheckpoint(stream, info, pos)
                                    for stream, info, pos in zip(streams, stats, self.offsets)]
            except (OSError, ValueError, KeyError, TypeError, IndexError, OverflowError):
                self.reset()
                raise
            result = dict(edges=EDGES, versions=deepcopy(self.versions),
                        pending=sum(len(p) for p in self.waiting),
                        unread=any(s.st_size > pos for s, pos in zip(stats, self.offsets)))
            if byte_budget is not None and result['unread'] and consumed >= byte_budget:
                result['continuation'] = sum(self.offsets)
            return result


@lru_cache(maxsize=4)
def _pair(root, identities):
    path = root / "geometry.json"
    count = LAYERS
    if path.is_file() and not path.is_symlink():
        centers = json.loads(path.read_bytes()).get("layer_x_mm")
        if centers is not None:
            require(isinstance(centers, list) and MIN_LAYERS <= len(centers) <= MAX_LAYERS)
            count = len(centers)
    return _JournalPair(count)


def tracking_monitor(root, *, byte_budget=None):
    paths = [root/'children.jsonl', root/'tracks.jsonl']
    if any(p.is_symlink() or not p.is_file() for p in paths):
        return None
    with paths[0].open('rb') as children, paths[1].open('rb') as tracks:
        streams = children, tracks
        ids = tuple((s.st_dev, s.st_ino) for s in (os.fstat(f.fileno()) for f in streams))
        source = seed_source(root)
        return _pair(root, ids).update(streams, source, byte_budget)

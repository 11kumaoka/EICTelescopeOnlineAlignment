"""Check standard EICrecon PODIO output against the resolved ACTS audit."""
import argparse
import json
import math
from collections import Counter
from pathlib import Path

from calibration.reconstruction.mosaix import podio_options
from geometry.mosaix import Geometry
from validation.check_mosaix_monitoring_tracking import replay, records
from validation.check_mosaix_track_monitoring import send_frames

TYPES = dict(EventHeader='EventHeader', MosaixRawHits='RawTrackerHit',
             MosaixRecHits='TrackerHit', MosaixMeasurements='Measurement2D',
             MosaixSeeds='TrackSeed', MosaixSeedParameters='TrackParameters',
             MosaixTrajectories='Trajectory', MosaixTrackParameters='TrackParameters',
             MosaixTracks='Track', MosaixTrackLinks='MCRecoTrackParticleLink')


def exercise(args):
    frames = [json.loads(line) for line in args.frames.read_text().splitlines() if not line.startswith('EOS')]
    # Repeat the same cluster on tile 0 on both sides of the TF 2 update.
    probe = [[i, 0, col, 30, 1] for col in (120, 121, 120) for i in range(6)]
    frames = [dict(hits=probe), frames[0], dict(hits=probe), *frames[1:]]
    for i, frame in enumerate(frames):
        frame['timeframe_id'] = i
    for n in (3, 4, 6):
        frames.append(dict(timeframe_id=len(frames), hits=[[i, 0, 120, 30, 1] for i in range(n)]))
    for enabled in (True, False):
        root = args.output / ('root' if enabled else 'control')
        root.mkdir(parents=True)
        Geometry().write_xml(root/'geometry.xml', acts_metadata=True)
        for workers in (1, 4):
            out = root / f'mxtf-{workers}-on'
            params = ['-PMosaixSplitting:MosaixHitReconstruction:enableClustering=1']
            replay(args.build, args.provider, root, 'mxtf', workers, True,
                   extra=params + (podio_options(out) if enabled else []),
                   extra_plugins=['podio'] if enabled else [],
                   send=lambda cmd, proc: send_frames(cmd, proc, frames, None))


def close(actual, expected):
    for a, b in zip(actual, expected, strict=True):
        assert math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-7), (a, b)


def xyz(vector):
    return vector.x, vector.y, vector.z


def relation(obj, collection):
    assert obj.isAvailable()
    oid = obj.getObjectID()
    assert oid.collectionID == collection.getID() and 0 <= oid.index < collection.size()
    return oid.index


def verify(out, filename="reconstructed.root"):
    import ROOT
    from podio import root_io

    ROOT.gSystem.Load('libedm4eic')
    reader = root_io.Reader(str(out/filename))
    children = records(out, 'children')
    tracks = records(out, 'tracks')
    pending = {}
    for child, audit in zip(children, tracks, strict=True):
        key = child['tfID'], child['eventID']
        assert key == (audit['tfID'], audit['eventID']) and key not in pending
        pending[key] = child, audit
    stats = Counter()
    for frame in reader.get('events'):
        meta = json.loads(str(frame.get_parameter('MosaixPhysicsEvent')))
        child, audit = pending.pop((meta['tfID'], meta['eventID']))
        assert meta == {k: v for k, v in child.items() if k not in ('rawHits', 'recHits', 'seedPaths')}
        assert meta['inputSequence'] == meta['tfID']
        stats[f"v{meta['alignmentVersion']}"] += 1
        assert set(frame.getAvailableCollections()) == set(TYPES)
        cols = {key: frame.get(key) for key in TYPES}
        for name, col in cols.items():
            expected = ('edm4hep::' if name == 'EventHeader' else 'edm4eic::') + TYPES[name] + 'Collection'
            if name == 'MosaixTrackLinks':
                expected = 'podio::LinkCollection<edm4eic::Track,edm4hep::MCParticle>'
            assert expected in str(col.getTypeName()), (name, col.getTypeName())
        assert cols['MosaixTrackLinks'].size() == 0 and cols['EventHeader'].size() == 1
        header = cols['EventHeader'].at(0)
        assert (header.getRunNumber(), header.getEventNumber()) == (meta['run'], meta['physicsEventNumber'])
        raw, rec, meas = (cols['Mosaix'+key] for key in ('RawHits', 'RecHits', 'Measurements'))
        assert [[h.getCellID(), h.getCharge(), h.getTimeStamp()] for h in raw] == child['rawHits']
        for i, (hit, data) in enumerate(zip(rec, child['recHits'], strict=True)):
            assert relation(hit.getRawHit(), raw) == meta['hits'][i].get('firstChildRawHitIndex', i)
            assert (hit.getCellID(), hit.getTime(), hit.getTimeError()) == (
                data['cellID'], data['timeNS'], data['timeErrorNS'])
            close(xyz(hit.getPosition()), data['positionMM'])
        assert meas.size() == audit['measurements'] == rec.size()
        assert sorted(relation(m.getHits(0), rec) for m in meas if m.getHits().size() == 1) == list(range(rec.size()))
        seeds = cols['MosaixSeeds']
        assert seeds.size() == cols['MosaixSeedParameters'].size()
        for i, seed in enumerate(seeds):
            assert relation(seed.getParams(), cols['MosaixSeedParameters']) == i
            path = [relation(h, rec) for h in seed.getHits()]
            if 'seedPaths' in child:
                assert sorted(meta['hits'][j]['parentRecHitIndex'] for j in path) == child['seedPaths'][i]
        resolved = audit['resolvedTracks']
        assert cols['MosaixTrajectories'].size() == cols['MosaixTrackParameters'].size() == len(resolved)
        for i, (track, row) in enumerate(zip(cols['MosaixTracks'], resolved, strict=True)):
            traj = track.getTrajectory()
            assert relation(traj, cols['MosaixTrajectories']) == i
            assert relation(traj.getSeed(), seeds) == row['seed']
            assert traj.getTrackParameters().size() == 1
            par = traj.getTrackParameters(0)
            assert relation(par, cols['MosaixTrackParameters']) == i
            bound = row['boundParameters']
            close([par.getLoc().a, par.getLoc().b, par.getPhi(), par.getTheta(), par.getQOverP(),
                   par.getTime()], [*bound[:5], bound[5]/299.792458])
            close([track.getTime(), track.getTimeError()],
                  [bound[5]/299.792458, math.sqrt(par.getCovariance()(5, 5))])
            close(xyz(track.getPosition()), row['positionMM'])
            close(xyz(track.getMomentum()), row['momentumGeV'])
            close([track.getChi2()], [row['chi2']])
            assert track.getNdf() == row['ndf'] and traj.getNMeasurements() == row['measurements']
            indices = [relation(m, meas) for m in track.getMeasurements()]
            assert sorted(indices) == sorted(s['measurement'] for s in row['states'])
            assert sorted(relation(meas.at(j).getHits(0), rec) for j in indices) == sorted(row['hitIndices'])
        stats.update(events=1, tracks=len(resolved), selected=len(audit['alignmentTracks']),
                     empty=int(not resolved), raw=raw.size(), rec=rec.size(), seeds=seeds.size())
    assert not pending and stats['events']
    print(out, dict(stats), flush=True)
    return stats


def compare(root):
    baseline = None
    for mode in ('root', 'control'):
        for workers in (1, 4):
            out = root/mode/f'mxtf-{workers}-on'
            if mode == 'root':
                stats = verify(out)
                assert stats['tracks'] > stats['selected'] and stats['empty'] and stats['v0'] and stats['v1']
            else:
                assert not (out/'reconstructed.root').exists()
            rows = [records(out, k) for k in ('parents', 'children', 'tracks')]
            for child in rows[1]:
                assert child['alignmentVersion'] == int(child['tfID'] >= 2)
                child.pop('physicsEventNumber')
            before, after = [next(c for c in rows[1] if c['tfID'] == i) for i in (0, 2)]
            assert len(before['rawHits']) == 18 and before['rawHits'] == after['rawHits']
            assert len(before['recHits']) == len(after['recHits']) == 6
            for a, b, hit in zip(before['recHits'], after['recHits'], before['hits'], strict=True):
                shift = .005 if hit['layer'] == 4 else 0
                assert math.isclose(b['positionMM'][1]-a['positionMM'][1], shift, abs_tol=1e-6)
            fits = [next(t for t in rows[2] if t['tfID'] == i)['resolvedTracks'] for i in (0, 2)]
            assert all(len(fit) == 1 for fit in fits) and fits[0][0]['chi2'] != fits[1][0]['chi2']
            if baseline is None:
                baseline = rows
            assert baseline == rows, out


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build', type=Path, default=Path('build/step1').resolve())
    parser.add_argument('--provider', type=Path, default=Path('result/libalgorithms_tracking.so').resolve())
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--frames', type=Path, default=Path('result/e2e/small/built/frames.jsonl'))
    parser.add_argument('--verify-only', action='store_true')
    args = parser.parse_args()
    if not args.verify_only:
        exercise(args)
    compare(args.output)

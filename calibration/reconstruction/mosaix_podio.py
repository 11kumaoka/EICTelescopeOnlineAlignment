"""Shared PODIO frame and resolved-track comparison for MOSAIX."""
import math

TYPES = dict(EventHeader='EventHeader', MosaixRawHits='RawTrackerHit',
             MosaixRecHits='TrackerHit', MosaixMeasurements='Measurement2D',
             MosaixSeeds='TrackSeed', MosaixSeedParameters='TrackParameters',
             MosaixTrajectories='Trajectory', MosaixTrackParameters='TrackParameters',
             MosaixTracks='Track', MosaixTrackLinks='MCRecoTrackParticleLink')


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


def verify_frame(frame, meta, child, audit):
    # The existing numerical and relation checks must never silently disappear.
    if not __debug__:
        raise RuntimeError("PODIO checks require Python assertions")
    assert meta == {k: v for k, v in child.items() if k not in ('rawHits', 'recHits', 'seedPaths')}
    assert meta['inputSequence'] == meta['tfID']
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
        if row.get('outlierIndices') and audit["alignmentDecisions"][i] == "accepted":
            # Recovery never promotes the excluded point into Track.measurements.
            excluded = [relation(m.getHits(0), rec) for m in traj.getOutliers_deprecated()]
            assert traj.getNOutliers() == row['outliers'] == len(excluded) == 1
            assert sorted(excluded) == sorted(row['outlierIndices'])
            assert not set(excluded).intersection(row['hitIndices'])
    return cols

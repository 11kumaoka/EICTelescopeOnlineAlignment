"""Replay an immutable MOSAIX track set with one DD4hep geometry per ACTS process."""
from collections import Counter
from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from calibration.alignment.mosaix import layer_sets
from calibration.alignment.mosaix_envelope import fit_air_envelope
from calibration.mosaix_tf_audit import unsigned
from calibration.reconstruction.mosaix import alignment_selection, reconstruct, split_parameters
from calibration.reconstruction.mosaix_podio import verify_frame
from calibration.reconstruction.set_residuals import HIST_BINS, HIST_LIMIT_UM
from geometry.mosaix import Geometry, LAYERS, MIN_LAYERS, TILES
from geometry.mosaix.model import finite_vector
from geometry.transforms import multiply, rotation_exp, rotation_log, transpose
from research_common import REPO, digest, write_json
from visualization.mosaix.attempts import AttemptVerifier


def geometry_hash(geometry):
    encoded = json.dumps(geometry, allow_nan=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(encoded.encode()).hexdigest()


def _corrected(geometry):
    if len(geometry.get('updates', [])) > 1:
        raise ValueError('Set replay requires one unambiguous geometry pose')
    return Geometry({**geometry, 'updates': geometry.get('updates') or [{}]}, pose='corrected')


def _center(model, layer):
    # MosaixMille::writeTrack uses the current mean of all 12 sensor origins.
    points = [model.tile_pose(layer, j).translation for j in range(TILES)]
    return tuple(math.fsum(axis) / TILES for axis in zip(*points))


def layer_x_mm(geometry):
    model = _corrected(geometry)
    return [_center(model, i)[0] for i in range(model.layer_count)]


def compose(geometry, delta, *, target_layers=None):
    """Apply a global [dx,dy,dz,rx,ry,rz] increment to each installed layer."""
    if len(delta) != len(geometry['layer_x_mm']):
        raise ValueError('Expected one correction per MOSAIX geometry layer')
    current, nominal = _corrected(geometry), Geometry(geometry)
    result = deepcopy(geometry)
    updates = (result.get('updates') or [{}])[0]
    result['updates'] = [updates]
    for i, change in enumerate(delta):
        finite_vector(change, 6, 'global layer correction')
        if target_layers is not None and i not in target_layers:
            if any(change):
                raise ValueError('Attempted to move a fixed or inactive MOSAIX layer')
            # Preserve the exact stored pose, including any initial survey correction.
            continue
        frame = current.layer_pose(i).updated(rotation_exp(change[3:]), change[:3], _center(current, i))
        # Move the Air module along X too, so even large longitudinal changes
        # do not inflate the module or cross into the next bounding tube.
        x, y, z = frame.translation
        result['layer_x_mm'][i] = x
        relative = multiply(frame.rotation, transpose(nominal.layer_pose(i).rotation))
        updates[str(i)] = dict(translation_mm=[0., y, z], rotation_vector_rad=list(rotation_log(relative)))
    return fit_air_envelope(result)


def alignment_layout(config, layer_count):
    """Keep the original MXTF mask distinct from the tracking and fit masks."""
    readout = config.get('active_layers', list(range(layer_count)))
    tracking = config.get('tracking', {}).get('layers', readout)
    for values, allowed in ((readout, range(layer_count)), (tracking, readout)):
        if (not isinstance(values, list) or len(values) < MIN_LAYERS
                or any(type(i) is not int or i not in allowed for i in values)
                or len(set(values)) != len(values)):
            raise ValueError('Set replay needs distinct tracking layers present in readout and geometry')
    tracking = sorted(tracking)
    count = len(tracking)
    # Preserve historical stand-alone replays without an acquisition config.
    selection = config.get('alignment', dict(min_layers=max(MIN_LAYERS, count - 1),
                                             require_endpoints=count > MIN_LAYERS,
                                             max_outliers=int(count > MIN_LAYERS)))
    fixed = selection.get('fixed_layers', [])
    if selection.get('mode', 'xyzrxyz') != 'xyzrxyz' or not isinstance(fixed, list):
        raise ValueError('Track Set replay requires rigid xyzrxyz alignment and a reference list')
    alignment = dict(schema='mosaix-layer-rigid-v1', active_layers=tracking,
                     target_layers=[i for i in tracking if i not in fixed], fixed_layers=fixed,
                     mode='xyzrxyz', **alignment_selection(selection, layer_count=count))
    layer_sets(alignment)
    return sum(1 << i for i in readout), sum(1 << i for i in tracking), alignment


def _rebase(stream, target, first_tf, count, readout_mask=(1 << LAYERS) - 1):
    """Copy a complete slice, changing only the sender's local TF number."""
    n = 0
    with stream.open('rb') as rows, target.open('x') as out:
        for raw in rows:
            row = json.loads(raw)
            if n >= count or unsigned(row['timeframe_id']) != first_tf + n:
                raise ValueError('Non-contiguous or extra MOSAIX parent in track set')
            if (row.get('active_layer_mask', (1 << LAYERS) - 1) != readout_mask
                    or not isinstance(row['hits'], list)):
                raise ValueError('Set replay requires the original readout mask and an MXTF hit array')
            row['timeframe_id'] = n
            out.write(json.dumps(row, allow_nan=False, separators=(',', ':')) + '\n')
            n += 1
        if n != count:
            raise ValueError('Truncated MOSAIX track set')
        out.write(f'EOS {n}\n')


def _fill_residual(hist, value):
    """Match TrackMonitoring's 400 bins in µm, with moments including both tails."""
    square = value * value
    if not math.isfinite(square):
        raise ValueError('Invalid stable track residual')
    width = 2 * HIST_LIMIT_UM / HIST_BINS
    index = 1 + HIST_BINS // 2 + math.floor(value / width)
    index = min(HIST_BINS + 1, max(0, index))
    hist['bins'][index] += 1
    hist['count'] += 1
    hist['sum'] += value
    hist['sum_squares'] += square


def _accumulate_residuals(histograms, surfaces, tracks):
    # MosaixTracking writes only smoothed measurements to states. Outliers
    # are stored separately, even when the track was rejected for alignment.
    for track in tracks:
        if len(track['states']) != track['measurements']:
            raise ValueError('Inconsistent stable track measurement count')
        for state in track['states']:
            if state['surface'] not in surfaces:
                raise ValueError('Unknown stable track surface')
            layer, rotation = surfaces[state['surface']]
            u, v = state['residualMM']
            # The tile origin cancels in the difference. As in TrackMonitoring,
            # histogram X is global Y and histogram Y is global Z.
            for axis, direction in zip('xy', rotation[1:], strict=True):
                _fill_residual(histograms[axis][layer], 1000 * (direction[0] * u + direction[1] * v))


def _statistics(directory, count, run_number, *, stable_model=None, layer_count=LAYERS, alignment=None):
    """Check the ACTS and Mille journals, including children with no selected tracks."""
    accepted = resolved = acts_ndf_sum = 0
    chi2, ratios, squares, fingerprints = [], [], [], []
    surface_map = directory / 'mille/surfaces.json'
    mapping = json.loads(surface_map.read_bytes()) if surface_map.exists() else []
    layers = {s['surface']: s['layer'] for s in mapping}
    if any(type(i) is not int or not 0 <= i < layer_count for i in layers.values()):
        raise ValueError('Track surface outside MOSAIX geometry')
    alignment = alignment or dict(active_layers=list(range(layer_count)), min_layers=max(MIN_LAYERS, layer_count-1))
    maximum = len(alignment['active_layers'])
    minimum = alignment.get('min_layers', maximum)
    if stable_model is not None:
        if not mapping or len(layers) != len(mapping):
            raise ValueError('Missing or duplicate stable track surface mapping')
        surfaces = {s['surface']: (s['layer'], stable_model.tile_pose(s['layer'], s['tile']).rotation)
                    for s in mapping}
        histograms = {axis: [dict(count=0, sum=0., sum_squares=0., bins=[0] * (HIST_BINS + 2))
                             for _ in range(layer_count)] for axis in 'xy'}
    layer_chi2 = [[] for _ in range(layer_count)]
    decisions = Counter()
    events = {}
    track_path = directory / 'tracks.jsonl'
    with track_path.open('rb') as rows, AttemptVerifier(track_path) as verifier:
        for row in map(json.loads, rows):
            verifier.check(row)
            key = unsigned(row['tfID']), unsigned(row['eventID'])
            tracks = row['alignmentTracks']
            if key in events or key[0] >= count:
                raise ValueError('Duplicate or out-of-range ACTS event')
            if (len(row['resolvedTracks']) != len(row['alignmentDecisions'])
                    or row['alignmentDecisions'].count('accepted') != len(tracks)):
                raise ValueError('Inconsistent ACTS track selection')
            events[key] = len(tracks)
            decisions.update(row['alignmentDecisions'])
            resolved += len(row['resolvedTracks'])
            if stable_model is not None:
                _accumulate_residuals(histograms, surfaces, row['resolvedTracks'])
            accepted += len(tracks)
            for i, track in enumerate(tracks):
                if track['chi2'] < 0 or not minimum <= len(track['states']) <= maximum:
                    raise ValueError('Invalid selected ACTS track')
                # Worker scheduling can change event order, never the selected
                # measurements, fitted states, outliers or per-track statistics.
                payload = json.dumps([*key, i, track], sort_keys=True, allow_nan=False, separators=(',', ':'))
                fingerprints.append(hashlib.sha256(payload.encode()).digest())
                chi2.append(track['chi2'])
                # An undefined ratio suppresses the diagnostic, never the fit.
                ndf = track.get('ndf')
                if type(ndf) is int and ndf > 0:
                    acts_ndf_sum += ndf
                    ratios.append(track['chi2'] / ndf)
                # Both arrays are written in the same ACTS state order, including backward tracks.
                if layers and 'measurementChi2' in track:
                    for state, value in zip(track['states'], track['measurementChi2'], strict=True):
                        layer_chi2[layers[state['surface']]].append(value)
                # Both local coordinates of smoothed (biased) measurement
                # residuals. Outliers have no measurement state in this list.
                for state in track['states']:
                    u, v = state['residualMM']
                    squares.append(u * u + v * v)
    chisq, sumsq = math.fsum(ratios), math.fsum(squares)
    if not math.isfinite(chisq + sumsq):
        raise ValueError('Non-finite ACTS track statistics')
    total = len(events)
    record = 0
    with (directory / 'mille/events.jsonl').open('rb') as rows:
        for row in map(json.loads, rows):
            if (row['run'] != run_number or row['version'] != 0 or row['sequence'] != row['tf']
                    or events.pop((row['tf'], row['event']), None) != len(row['tracks'])):
                raise ValueError('ACTS/Mille event or selection mismatch')
            for track in row['tracks']:
                if unsigned(track['record']) != record:
                    raise ValueError('Out-of-order Mille records')
                record += 1
    if events or record != accepted or (accepted and not (directory / 'mille/v0.bin').stat().st_size):
        raise ValueError('Incomplete Mille journal or binary')
    stats = dict(events=total, resolved=resolved, tracks=accepted, decisions=dict(decisions),
                 acts_ndf_sum=acts_ndf_sum if len(ratios) == accepted else None,
                 accepted_digest=hashlib.sha256(b''.join(sorted(fingerprints))).hexdigest(),
                 mean_chi2=math.fsum(chi2) / accepted if accepted else None,
                 layer_chi2=[math.fsum(a) / len(a) if a else None for a in layer_chi2],
                 chi2_ndf=chisq / accepted if accepted and len(ratios) == accepted else None,
                 residual_um=1_000 * math.sqrt(sumsq / (2 * len(squares))) if squares else None)
    if stable_model is not None:
        stats['stable_residuals'] = histograms
    return stats


def _offsets(stream):
    """Index byte positions only. JANA workers need not write in TF order."""
    offsets = {}
    while True:
        pos = stream.tell()
        row = stream.readline()
        if not row:
            return offsets
        obj = json.loads(row)
        key = unsigned(obj['tfID']), unsigned(obj['eventID'])
        if key in offsets:
            raise ValueError('Duplicate MOSAIX child event')
        offsets[key] = pos


def _verify_frames(directory, spec, frames):
    from visualization.mosaix.event_monitor import LIMIT
    with (directory / 'children.jsonl').open('rb') as children, (directory / 'tracks.jsonl').open('rb') as tracks:
        child_pos, track_pos = _offsets(children), _offsets(tracks)
        expected = {}
        with (directory / 'parents.jsonl').open('rb') as parents:
            for row in map(json.loads, parents):
                tf = unsigned(row['tfID'])
                if (tf >= spec['count'] or tf in expected or row['run'] != spec['runNumber']
                        or row['alignmentVersion'] != 0 or row['inputSequence'] != tf):
                    raise ValueError('Invalid parent in final set replay')
                expected[tf] = unsigned(row['children'])
        if (len(expected) != spec['count'] or sum(expected.values()) != len(child_pos)
                or child_pos.keys() != track_pos.keys() or len(child_pos) != spec['events']):
            raise ValueError('Incomplete parent or child audit for final replay')
        # The final journals can be very large and JANA workers can flush out
        # of order. Keep only offsets, and only use them after ROOT validation.
        keys = sorted(child_pos)
        selected = set(keys[-LIMIT:])
        pinned = {(tf-spec['firstTF'], event) for tf, event in spec.get('exampleEvents', [])}
        selected.update(pinned & child_pos.keys())
        offsets = [(child_pos[key], track_pos[key]) for key in sorted(selected)]
        for frame in frames:
            meta = json.loads(str(frame.get_parameter('MosaixPhysicsEvent')))
            key = tf, event = unsigned(meta['tfID']), unsigned(meta['eventID'])
            if (str(frame.get_parameter('MosaixRunID')) != spec['sourceRunID']
                    or any(meta.get(k) != spec[k] for k in (
                        'sourceRunID', 'trackSetID', 'initialCalibrationID', 'appliedCalibrationID',
                        'geometryHash', 'alignmentIteration', 'alignmentStatus'))
                    or meta['originalTFID'] != spec['firstTF'] + tf or meta['alignmentVersion'] != 0
                    or meta['run'] != spec['runNumber'] or key not in child_pos or event >= expected.get(tf, 0)):
                raise ValueError('PODIO event outside its set or incorrect applied calibration')
            children.seek(child_pos.pop(key))
            tracks.seek(track_pos.pop(key))
            verify_frame(frame, meta, json.loads(children.readline()), json.loads(tracks.readline()))
        if child_pos:
            raise ValueError('Missing final PODIO events')
        return offsets


def _verify_root(directory):
    """Finalize and read back the new file in a separate ROOT process."""
    import ROOT
    from podio import root_io

    spec = json.loads((directory / 'set.json').read_text())
    path = str(directory / 'reconstructed.root')
    ROOT.gSystem.Load('libedm4eic')
    if not Path(path).is_file():
        raise ValueError('Missing final PODIO file')
    with ROOT.TFile.Open(path, 'UPDATE') as output:
        if output.TestBit(ROOT.TFile.kRecovered) or not output.Get('podio_metadata'):
            raise ValueError('Missing PODIO metadata or recovered ROOT file')
        tree = output.Get('events')
        if (tree.GetEntries() if tree else 0) != spec['events']:
            raise ValueError('Incorrect number of final PODIO events')
        # Also identify a metadata-only file when no parent produced a child.
        output.cd()
        if ROOT.TObjString(json.dumps(spec, sort_keys=True)).Write('MosaixTrackSet') <= 0:
            raise ValueError('Could not write MOSAIX track set metadata')
    with ROOT.TFile.Open(path) as result:
        if (result.TestBit(ROOT.TFile.kRecovered)
                or json.loads(str(result.Get('MosaixTrackSet').GetString())) != spec):
            raise ValueError('Incorrect file-level MOSAIX set metadata')
    reader = root_io.Reader(path)
    offsets = _verify_frames(directory, spec, reader.get('events') if spec['events'] else ())
    write_json(directory/'display-offsets.json', offsets)


def replay(directory, stream, geometry, mask, *, run_id, run_number, set_id, first_tf, count,
           iteration, calibration_id='', initial_id='', status='TRIAL', final=False, seed_mm=5.,
           preferred_mm=1., cut=15., workers=1, build=None, provider=None, tracking_variant=None,
           acquisition=None):
    """One set, one local snapshot (version 0), no mailbox or live geometry changes.

    The caller owns a fresh scratch directory and retains only the verified
    reconstructed.root from the final pass. The immutable source is never edited.
    """
    directory = Path(directory).resolve()
    directory.mkdir(exist_ok=True)
    if any(directory.iterdir()):
        raise ValueError('Set replay requires a fresh scratch directory')
    for value in (set_id, first_tf, iteration, run_number, count):
        unsigned(value)
    if not count or first_tf + count > 2**64 or not run_id or (final and not calibration_id):
        raise ValueError('Invalid track set identity or missing final calibration ID')
    finite_vector([seed_mm, cut], 2, 'tracking thresholds', positive=True)
    if not 0 <= preferred_mm < seed_mm or workers < 1:
        raise ValueError('Invalid preferred seed search or worker count')
    build = Path(build or REPO / 'build/step1').resolve()
    provider = Path(provider or REPO / 'result/libalgorithms_tracking.so').resolve()
    mask = Path(mask).resolve(strict=True)
    model = _corrected(geometry)
    model.compact(acts_metadata=True).write(
        directory / 'reconstruction.xml', encoding='utf-8', xml_declaration=True)
    # The source manifest owns event and track selection. Older stand-alone
    # replays have no acquisition config and retain their original defaults.
    config = acquisition or {}
    tracking = config.get('tracking', dict(recovery='1'))
    recovery = tracking.get('recovery', '0')
    width = config.get('integration_window_ps', 50_000_000)
    hit_limit = config.get('max_raw_hits_per_tf', 1000 if acquisition is None else 0)
    unfolder = dict(config.get('unfolder', dict(event_identification='time', min_track_hits=3,
                                                search_time_ns=50000, search_window_range=1)))
    unfolder.update(max_residual=seed_mm, preferred_seed_residual_mm=preferred_mm)
    readout_mask, tracking_mask, alignment = alignment_layout(config, model.layer_count)
    write_json(directory / 'alignment.json', alignment)
    replay_config = dict(unfolder=unfolder, tracking=tracking, clustering=config.get('clustering', True),
                         integration_window_ps=width, max_raw_hits_per_tf=hit_limit)
    params = split_parameters(replay_config, pixel_mask=mask, alignment_file=directory / 'alignment.json',
                              layer_mask=tracking_mask, layer_count=model.layer_count)
    params['MosaixMille:versioned'] = 0
    options = [f'-P{k}={v}' for k, v in params.items()]
    # Omit the unused branch dump only for ephemeral trials. Final replay
    # and acquisition retain every attempt. Legacy/debug callers stay inline.
    if config.get('monitoring', {}).get('compact_diagnostics') and tracking_variant is None:
        mode = 'sidecar' if final else 'summary'
        options.append(f'-Pmosaix_tracking_audit:diagnostics={mode}')
    if final and tracking_variant is not None:
        raise ValueError('Tracking comparisons cannot publish calibrations')
    if final:
        spec = dict(sourceRunID=run_id, runNumber=run_number, trackSetID=set_id, firstTF=first_tf,
                    count=count, initialCalibrationID=initial_id, appliedCalibrationID=calibration_id,
                    geometryHash=geometry_hash(geometry), alignmentIteration=iteration, alignmentStatus=status,
                    sourceWireSHA256=digest(stream), maskSHA256=digest(mask), ckfChi2Cut=cut,
                    seedRadiusMM=seed_mm, preferredSeedRadiusMM=preferred_mm,
                    integrationWindowPs=width, recovery=recovery,
                    shortSeeds=recovery in ('1', 'seeds'), tileRetry=recovery == '1')
        write_json(directory / 'provenance.json', spec)
        options.extend([f'-PMosaixTimeframeSplitter:set_provenance={directory}/provenance.json',
                        f'-PMosaixTimeframeSplitter:parent_audit={directory}/parents.jsonl'])
    with TemporaryDirectory(dir=directory) as temp:
        local = Path(temp) / 'wire.jsonl'
        _rebase(Path(stream), local, first_tf, count, readout_mask)
        reconstruct(build, provider, directory, local, count, cut, workers=workers, extra=options,
                    mxtf=True, run_id=run_id, run_number=run_number, recovery=recovery,
                    integration_window_ps=width, layer_count=model.layer_count,
                    write_podio=final, child_audit=final or tracking_variant is not None,
                    enhanced_tracking=True if tracking_variant is None else tracking_variant)
    stats = _statistics(directory, count, run_number, layer_count=model.layer_count, alignment=alignment,
                        stable_model=model if final and status == 'STABLE' else None)
    if final:
        examples = config.get('monitoring', {}).get('example_events', [])
        if examples:
            spec['exampleEvents'] = [[tf, event] for tf, event in examples if first_tf <= tf < first_tf + count]
        write_json(directory / 'set.json', dict(spec, events=stats['events'], resolvedTracks=stats['resolved'],
                                                acceptedTracks=stats['tracks'], acceptedDigest=stats['accepted_digest']))
        log_path = directory / 'verify.log'
        try:
            with log_path.open('x') as log:
                subprocess.run([sys.executable, '-B', '-m', 'calibration.reconstruction.set_replay', str(directory)],
                               cwd=REPO, stdout=log, stderr=subprocess.STDOUT, check=True)
        except subprocess.CalledProcessError as exc:
            reason = log_path.read_text(errors='replace').strip().splitlines()[-1:]
            raise RuntimeError(f'PODIO verification failed in {directory}: {" ".join(reason)}') from exc
    return stats


if __name__ == '__main__':
    _verify_root(Path(sys.argv[1]))

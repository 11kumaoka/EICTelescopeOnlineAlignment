"""Replay six MXCR inputs and verify the MOSAIX JANA PhysicsEvent children."""

import argparse
from collections import Counter
import json
from math import isclose, isfinite
import os
from pathlib import Path

from geometry.mosaix import Geometry
from geometry.mosaix.cellid import decode, encode
from mosaixReplayer.mxcr import HEARTBEAT_HEADER, TRIGGER_HEADER
from mosaixReplayer.mxcr_export import data_record, header
from research_common import digest, write_json
from validation.check_direct_mxcr import PROFILE, run


def pixels(tf, layer):
    if tf == 1:
        return [(120, 30)]
    if tf == 2:
        return [(120, 30), (120, 400)]
    if tf == 3 and layer in {0, 2, 5}:
        return [(120, 30)]
    if tf == 4:
        return [(50 + (17 * layer if layer >= 2 else 0), 30)] + ([(67, 30)] if layer == 1 else [])
    return []


def hit_window(layer, adjacent):
    # Exercise the configured one-window correlation without changing the finder.
    return 2 + layer % 2 if adjacent else 2


def write_fixture(directory, adjacent=False, *, pixel_source=pixels, tile=0):
    directory.mkdir()
    sources = []
    for layer in range(6):
        name = f'layer{layer}'
        path, index = directory / f'{name}.mxcr', directory / f'{name}.jsonl'
        with path.open('xb') as data, index.open('x') as timings:
            def put(ps, payload):
                print(json.dumps(dict(offset=data.tell(), length=len(payload), scheduled_ps=ps)),
                      file=timings)
                data.write(payload)

            put(0, header(dict(source=dict(chip_name=name), acquisition=dict(
                clock_hz=40_000_000, sync_interval_cycles=2000))))
            for tf in range(6):
                start = 65500 + 11 * layer + 12 * tf
                ps = tf * 600_000_000
                put(ps, TRIGGER_HEADER.pack(2, start % 65536, tf + 1, start + 1, layer * 17))
                addresses = pixel_source(tf, layer)
                if addresses:
                    put(ps + 200_000_000, data_record(tile, start + hit_window(layer, adjacent), tf,
                                                     addresses, PROFILE, tag_offset=0))
            put(3_100_000_000, HEARTBEAT_HEADER.pack(3, 0, 6, start + 3))
        sources.append(dict(layer=layer, chip=name, file=path.name, index=index.name,
                            sha256=digest(path), index_sha256=digest(index)))
    write_json(directory / 'manifest.json', dict(sources=sources))


def verify_parents(parents, mxtf, adjacent):
    if len(parents) != 5:
        raise ValueError('Wrong parent count')
    for tf, record in enumerate(parents):
        expected = [[encode(layer, 0, x, z), 1, hit_window(layer, adjacent) * 50_000_000]
                    for layer in range(6) for x, z in pixels(tf, layer)]
        if record[:5] != [tf, 42, 0, 1, expected]:
            raise ValueError(f'Wrong parent identity or raw hits for TF {tf}')
        if mxtf:
            windows = [[decode(cell)[0], ps // 50_000_000, ps, 10**12, 50_000_000, 10**12]
                       for cell, _, ps in expected]
            if record[6] != windows or json.loads(record[5]) != dict(
                    schema='mosaix-common-tf-v1', timeframe_id=tf, time_basis='tf_relative_window',
                    integration_window_ps=50_000_000):
                raise ValueError(f'Wrong MXTF parent windows for TF {tf}')


def verify(output, parents, geometry, alignment_start, mxtf=False, adjacent=False):
    children = sorted((json.loads(line) for line in (output / 'children.jsonl').read_text().splitlines()),
                      key=lambda event: (event['tfID'], event['eventID']))
    expected = [(1, 0, 6, 6), (2, 0, 6, 6), (2, 1, 6, 6), (3, 0, 3, 3), (4, 0, 6, 7)]
    seen = [(event['tfID'], event['eventID'], event['nLayers'], len(event['hits'])) for event in children]
    if seen != expected:
        raise ValueError(f'Unexpected candidate structure: {seen}')
    if sorted(e['physicsEventNumber'] for e in children) != list(range(len(children))):
        raise ValueError('Wrong PhysicsEvent numbering')
    covered = Counter()
    for event in children:
        tf = event['tfID']
        shifted = alignment_start is not None and tf >= alignment_start
        if (alignment_start is not None
                and (event.get('alignmentVersion'), event.get('inputSequence')) != (int(shifted), tf)):
            raise ValueError('Child did not inherit the alignment snapshot from its parent')
        basis = 'tf_relative_window' if mxtf else 'nominal_window'
        triggers = None if mxtf else [tf + 1, tf + 2]
        if (event['run'], event['timeBasis'], event.get('triggerIds'), event['tfComplete']) != (
                42, basis, triggers, False):
            raise ValueError('Changed parent identity or time basis')
        expected_layers = Counter({layer: 1 for layer in range(6) if pixels(tf, layer)})
        if tf == 4:
            expected_layers[1] += 1
        if Counter(hit['layer'] for hit in event['hits']) != expected_layers:
            raise ValueError('Wrong candidate layer coverage')
        paths = [event['forwardHitIds']]
        if event['backwardHitIds'] != paths[0]:
            paths.append(event['backwardHitIds'])
        if event['seedPaths'] != paths:
            raise ValueError('Seed paths differ from the directional candidates')
        for hit, raw, rec in zip(event['hits'], event['rawHits'], event['recHits'], strict=True):
            index = hit['parentRawHitIndex']
            covered[tf, index] += 1
            if raw != parents[tf][4][index]:
                raise ValueError(f'Child RawHit differs from parent TF {tf} index {index}')
            cell = rec['cellID']
            layer, tile, x, z = decode(cell)
            if (cell != raw[0]
                    or layer != hit['layer'] or (x, z) not in pixels(tf, layer)):
                raise ValueError('Wrong parent hit association')
            expected_position = geometry.pixel_global(layer, tile, x, z)
            if shifted and (layer, tile) == (4, 0):
                gx, gy, gz = expected_position
                expected_position = gx, gy + 0.005, gz
            if any(not isclose(a, b, abs_tol=0.002)
                   for a, b in zip(rec['positionMM'], expected_position, strict=True)):
                raise ValueError(f'Wrong reconstructed global position: {rec}, {expected_position}')
            rel = hit_window(layer, adjacent)
            if mxtf:
                nominal = dict(relativeWindow=rel, startSeconds=[rel * 50_000_000, 10**12],
                               durationSeconds=[50_000_000, 10**12])
                if hit['sequence'] is not None:
                    raise ValueError('Unexpected MXTF hit sequence')
            else:
                rel += 12 * tf
                nominal = dict(absoluteWindow=65500 + 11 * layer + rel, relativeWindow=rel,
                               startSeconds=[rel * 2000, 40_000_000], durationSeconds=[2000, 40_000_000])
            if hit['nominalWindow'] != nominal:
                raise ValueError(f'Changed exact window metadata: {hit}')
            if rec['timeNS'] != rel * 50_000 or rec['timeErrorNS'] != 50_000:
                raise ValueError('Changed representative hit time or window width')
    # This fixture assigns every input hit to exactly one child, including
    # the two alternatives on layer 1 of TF 4.
    if covered != Counter((tf, i) for tf, row in enumerate(parents) for i in range(len(row[4]))):
        raise ValueError('Missing or multiply assigned fixture hits')
    return children


def verify_tracking(output, children):
    records = sorted((json.loads(line) for line in (output / 'tracks.jsonl').read_text().splitlines()),
                     key=lambda event: (event['tfID'], event['eventID']))
    if len(records) != len(children):
        raise ValueError('Missing child ACTS results')
    for record, child in zip(records, children, strict=True):
        tf = child['tfID']
        tracks = record['tracks']
        resolved = record['resolvedTracks']
        if ((record['tfID'], record['eventID']) != (tf, child['eventID'])
                or record['measurements'] != len(child['hits'])):
            raise ValueError('ACTS inputs differ from child RecHits')
        for track in tracks:
            states = track['states']
            indices = {state['measurement'] for state in states}
            values = [track['chi2'], *track['boundParameters']]
            values.extend(x for state in states for x in state['residualMM'])
            if (len(states) != track['measurements'] or len(indices) != len(states)
                    or not indices <= set(range(record['measurements']))
                    or len(track['boundParameters']) != 6
                    or any(len(state['residualMM']) != 2 for state in states)
                    or not all(x is not None and isfinite(x) for x in values)):
                raise ValueError(f'Invalid ACTS audit for TF {tf}: {track}')
        selected = []
        decisions = []
        for track in resolved:
            layers = [decode(child['recHits'][i]['cellID'])[0] for i in track['hitIndices']]
            if track['outliers']:
                decisions.append('outlier')
            elif len(layers) != 6:
                decisions.append('measurementCount')
            elif len(set(layers)) != 6:
                decisions.append('duplicateLayer')
            else:
                decisions.append('accepted')
                selected.append(track)
        if record['alignmentTracks'] != selected or record['alignmentDecisions'] != decisions:
            raise ValueError(f'Incorrect alignment selection or changed ACTS state: {record}')
        if tf == 3:
            if tracks or resolved:
                raise ValueError('Three-layer candidate passed the four-measurement CKF cut')
            continue
        if not tracks or any(not 4 <= track['measurements'] <= 6 for track in tracks):
            raise ValueError(f'Unexpected accepted ACTS measurements: {record}')
        if len(resolved) != 1 or resolved[0] not in tracks:
            raise ValueError(f'Unexpected ambiguity resolution: {record}')
        if tf == 4 and (len(tracks) != 2 or resolved[0]['chi2'] != min(t['chi2'] for t in tracks)):
            raise ValueError(f'Duplicate fit was not resolved in favor of lower chi²: {record}')
    return records


def publish_correction(mailbox, compact, config):
    expected = dict(base_geometry_sha256=digest(compact), alignment_config_sha256=digest(config))
    candidate = mailbox / 'fixture.tmp'
    write_json(candidate, dict(schema='telescope-validated-alignment-v1', validated=True,
                              run_id='direct-mxcr', parent_version=0, identity=expected,
                              corrections=[dict(volume_id=encode(4, 0, 0, 0),
                                                translation_mm=[0, 0.005, 0],
                                                rotation_vector_rad=[0, 0, 0])]))
    candidate.rename(mailbox / 'parent-0.json')


def comparable(children):
    # verify() first checks each exact wire-specific time and provenance field.
    # Express both outputs in windows since TF start (12 windows per fixture TF).
    result = []
    for child in children:
        row = dict(child)
        origin = 12 * row['tfID'] if row.pop('timeBasis') == 'nominal_window' else 0
        row.pop('triggerIds', None)
        row['hits'] = [dict(hit, sequence=None, nominalWindow=hit['nominalWindow']['relativeWindow'] - origin)
                       for hit in row['hits']]
        row['recHits'] = [dict(rec, timeNS=rec['timeNS'] - origin * 50_000) for rec in row['recHits']]
        result.append(row)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build', type=Path, default=Path('build/mosaix-splitting'))
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--acts', action='store_true', help='Also load and check MosaixTracking')
    parser.add_argument('--aligned-provider', type=Path,
                        help='Patched libalgorithms_tracking.so for the alignment boundary check')
    parser.add_argument('--adjacent-windows', action='store_true',
                        help='Shift odd layers by one window in the input fixture')
    parser.add_argument('--compare-mxtf', action='store_true',
                        help='Replay the same input through ETFB and MXTF and compare both worker counts')
    parser.add_argument('--mxtf-endpoint', default='tcp://127.0.0.1:5569')
    parser.add_argument('--mailbox', action='store_true', help='Check that a legacy SVT-shaped fixture cannot bypass MOSAIX approval')
    args = parser.parse_args()
    if args.compare_mxtf and (not args.aligned_provider or args.mailbox):
        parser.error('--compare-mxtf uses --acts --aligned-provider with a fixed alignment boundary')
    if args.aligned_provider and not args.acts:
        parser.error('--aligned-provider requires --acts')
    if args.mailbox and not args.aligned_provider:
        parser.error('--mailbox requires --aligned-provider')
    output = args.output.resolve()
    output.mkdir()
    geometry = Geometry()
    compact = output / 'mosaix.xml'
    geometry.write_xml(compact, acts_metadata=args.acts)
    eic_env = {}
    if args.acts:
        eic_env['LD_LIBRARY_PATH'] = f'{args.build.resolve()}:{os.environ.get("LD_LIBRARY_PATH", "")}'
    export = output / 'export'
    write_fixture(export, args.adjacent_windows)
    baseline = check_path(args, output, export, geometry, compact, eic_env.copy())
    if args.compare_mxtf:
        target = output / 'mxtf'
        target.mkdir()
        other = check_path(args, target, export, geometry, compact, eic_env.copy(), args.mxtf_endpoint)
        compare_results(baseline, other, 'ETFB vs MXTF')
        print('ETFB and MXTF agree after the TF time-origin conversion')


def compare_results(left, right, label):
    for name in left:
        for a, b in zip(left[name], right[name], strict=True):
            if a != b:
                raise ValueError(f'{label}: {name} mismatch: {a} vs {b}')


def check_path(args, output, export, geometry, compact, eic_env, endpoint=None):
    mode = 'MXTF' if endpoint else 'ETFB'
    parent_output = output / 'parents-only'
    run(export, parent_output, args.build, mxtf_endpoint=endpoint)
    parents = [json.loads(line) for line in (parent_output / 'events.jsonl').read_text().splitlines()]
    verify_parents(parents, bool(endpoint), args.adjacent_windows)
    print(f'{mode}: {len(parents)} parents, {sum(len(row[4]) for row in parents)} raw hits')
    if args.aligned_provider:
        eic_env['LD_PRELOAD'] = str(args.aligned_provider.resolve(strict=True))
    alignment_start = (len(parents) if args.mailbox else 2) if args.aligned_provider else None
    if args.mailbox:
        alignment_config = Path('calibration/alignment/config/mosaix_yz.json').resolve()
    baseline = None
    for threads in (1, 4):
        target = output / f'threads-{threads}'
        plugins = ['dd4hep', 'evaluator', 'acts', 'algorithms_init', 'beam', 'MosaixSplitting', 'MosaixChildAudit']
        parameters = [f'-Pdd4hep:xml_files={compact}', '-PMosaixTimeframeSplitter:event_identification=track',
                      '-Pmosaix_seed_tracks=1', '-Pmosaix_child_audit:check_seeds=1',
                      f'-Pmosaix_child_audit:output={target / "children.jsonl"}']
        if args.acts:
            plugins.append('MosaixTracking')
            parameters.extend(['-Pacts:MaterialMap=',
                               f'-Pmosaix_tracking_audit:output={target / "tracks.jsonl"}'])
        if args.aligned_provider:
            parameters.append('-PMosaixSplitting:eventAlignment=1')
            if args.mailbox:
                mailbox = target / 'alignment-mailbox'
                if not args.acts:
                    plugins.append('MosaixTracking')
                    parameters.append('-Pacts:MaterialMap=')
                plugins.append('MosaixMille')
                parameters.extend(['-Ptelescope_zmq_source:mosaix_simulation=1',
                                   '-PMosaixMille:versioned=1', f'-PMosaixMille:output={target}/mille'])
                parameters.extend([f'-Ptelescope_zmq_source:alignment_mailbox={mailbox}',
                                   f'-PMosaixSplitting:alignmentConfig={alignment_config}'])
            else:
                parameters.extend(['-Ptelescope_zmq_source:alignment_first_sequence=2',
                                   f'-Ptelescope_zmq_source:alignment_volume={encode(4, 0, 0, 0)}',
                                   '-Ptelescope_zmq_source:alignment_global_y_mm=0.005'])
        run(export, target, args.build, threads=threads, audit_parent=False, mxtf_endpoint=endpoint,
            extra_plugins=plugins, extra_parameters=parameters, eicrecon_env=eic_env,
            on_ready=(lambda: publish_correction(mailbox, compact, alignment_config)) if args.mailbox else None)
        if args.mailbox:
            active = json.loads((mailbox / 'active.json').read_text())
            if active['version'] != 0 or not (mailbox/'rejection-0.json').exists():
                raise ValueError('Legacy candidate bypassed simulation approval')
        children = verify(target, parents, geometry, alignment_start, bool(endpoint), args.adjacent_windows)
        tracks = verify_tracking(target, children) if args.acts else []
        # The global ordinal depends on JANA dispatch order. Keep all other
        # fields, including the original times, for the worker comparison.
        stable = [{k: v for k, v in child.items() if k != 'physicsEventNumber'} for child in children]
        result = dict(parents=[row[:5] for row in parents], children=stable, tracks=tracks)
        if baseline is not None:
            compare_results(baseline, result, f'{mode} 1 vs 4 threads')
        baseline = result
        print(f'{mode} {threads} threads: {len(children)} PhysicsEvents, '
              f'{sum(len(child["recHits"]) for child in children)} RecHits, '
              f'{sum(len(child["seedPaths"]) for child in children)} seeds')
        if args.acts:
            print(f'{sum(len(row["tracks"]) for row in tracks)} CKF tracks, '
                  f'{sum(len(row["resolvedTracks"]) for row in tracks)} resolved ACTS tracks')
    return baseline | {'children': comparable(baseline['children'])}


if __name__ == '__main__':
    main()

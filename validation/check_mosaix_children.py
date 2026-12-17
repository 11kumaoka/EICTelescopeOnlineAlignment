"""Replay six MXCR inputs and verify the MOSAIX JANA PhysicsEvent children."""

import argparse
from collections import Counter
import json
from math import isclose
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


def write_fixture(directory):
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
                if pixels(tf, layer):
                    put(ps + 200_000_000, data_record(0, start + 2, tf, pixels(tf, layer),
                                                     PROFILE, tag_offset=0))
            put(3_100_000_000, HEARTBEAT_HEADER.pack(3, 0, 6, start + 3))
        sources.append(dict(layer=layer, chip=name, file=path.name, index=index.name,
                            sha256=digest(path), index_sha256=digest(index)))
    write_json(directory / 'manifest.json', dict(sources=sources))


def verify(output, parents, geometry, alignment_start):
    children = sorted((json.loads(line) for line in (output / 'children.jsonl').read_text().splitlines()),
                      key=lambda event: (event['tfID'], event['eventID']))
    expected = [(1, 0, 6, 6), (2, 0, 6, 6), (2, 1, 6, 6), (3, 0, 3, 3), (4, 0, 6, 7)]
    seen = [(event['tfID'], event['eventID'], event['nLayers'], len(event['hits'])) for event in children]
    if seen != expected:
        raise ValueError(f'Unexpected candidate structure: {seen}')
    if sorted(e['physicsEventNumber'] for e in children) != list(range(len(children))):
        raise ValueError('Wrong PhysicsEvent numbering')
    for event in children:
        tf = event['tfID']
        shifted = alignment_start is not None and tf >= alignment_start
        if (alignment_start is not None
                and (event.get('alignmentVersion'), event.get('inputSequence')) != (int(shifted), tf)):
            raise ValueError('Child did not inherit the alignment snapshot from its parent')
        if (event['run'], event['timeBasis'], event['triggerIds'], event['tfComplete']) != (
                42, 'nominal_window', [tf + 1, tf + 2], False):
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
        for hit, rec in zip(event['hits'], event['recHits'], strict=True):
            cell = rec['cellID']
            layer, tile, x, z = decode(cell)
            if (cell != parents[tf][4][hit['parentRawHitIndex']][0]
                    or layer != hit['layer'] or (x, z) not in pixels(tf, layer)):
                raise ValueError('Wrong parent hit association')
            expected_position = geometry.pixel_global(layer, tile, x, z)
            if shifted and (layer, tile) == (4, 0):
                gx, gy, gz = expected_position
                expected_position = gx, gy + 0.005, gz
            if any(not isclose(a, b, abs_tol=0.002)
                   for a, b in zip(rec['positionMM'], expected_position, strict=True)):
                raise ValueError(f'Wrong reconstructed global position: {rec}, {expected_position}')
            rel = 12 * tf + 2
            if hit['nominalWindow'] != dict(
                    absoluteWindow=65500 + 11 * layer + rel, relativeWindow=rel,
                    startSeconds=[rel * 2000, 40_000_000], durationSeconds=[2000, 40_000_000]):
                raise ValueError('Changed exact window metadata')
            if rec['timeNS'] != rel * 50_000 or rec['timeErrorNS'] != 50_000:
                raise ValueError('Changed representative hit time or window width')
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
    return sum(len(record['resolvedTracks']) for record in records)


def publish_correction(mailbox, compact, config):
    expected = dict(base_geometry_sha256=digest(compact), alignment_config_sha256=digest(config))
    active = json.loads((mailbox / 'active.json').read_text())
    if active['identity'] != expected or active['version'] != 0:
        raise ValueError('Wrong initial MOSAIX alignment identity')
    candidate = mailbox / 'fixture.tmp'
    write_json(candidate, dict(schema='telescope-validated-alignment-v1', validated=True,
                              run_id=active['run_id'], parent_version=0, identity=expected,
                              corrections=[dict(volume_id=encode(4, 0, 0, 0),
                                                translation_mm=[0, 0.005, 0],
                                                rotation_vector_rad=[0, 0, 0])]))
    candidate.rename(mailbox / 'parent-0.json')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build', type=Path, default=Path('build/mosaix-splitting'))
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--acts', action='store_true', help='Also load and check MosaixTracking')
    parser.add_argument('--aligned-provider', type=Path,
                        help='Patched libalgorithms_tracking.so for the alignment boundary check')
    parser.add_argument('--mailbox', action='store_true', help='Use a fixture candidate in the live mailbox')
    args = parser.parse_args()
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
    write_fixture(export)
    parent_output = output / 'parents-only'
    run(export, parent_output, args.build)
    parents = [json.loads(line) for line in (parent_output / 'events.jsonl').read_text().splitlines()]
    if len(parents) != 5 or parents[0][4]:
        raise ValueError('Wrong parent count or missing empty parent')
    if args.aligned_provider:
        eic_env['LD_PRELOAD'] = str(args.aligned_provider.resolve(strict=True))
    alignment_start = (0 if args.mailbox else 2) if args.aligned_provider else None
    if args.mailbox:
        alignment_config = output / 'alignment-fixture.json'
        write_json(alignment_config, dict(detector='MOSAIX', scope='validated-candidate fixture'))
    baseline = None
    for threads in (1, 4):
        target = output / f'threads-{threads}'
        plugins = ['dd4hep', 'evaluator', 'acts', 'algorithms_init', 'beam', 'MosaixSplitting', 'MosaixChildAudit']
        parameters = [f'-Pdd4hep:xml_files={compact}',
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
                parameters.extend([f'-Ptelescope_zmq_source:alignment_mailbox={mailbox}',
                                   f'-PMosaixSplitting:alignmentConfig={alignment_config}'])
            else:
                parameters.extend(['-Ptelescope_zmq_source:alignment_first_sequence=2',
                                   f'-Ptelescope_zmq_source:alignment_volume={encode(4, 0, 0, 0)}',
                                   '-Ptelescope_zmq_source:alignment_global_y_mm=0.005'])
        run(export, target, args.build, threads=threads, audit_parent=False,
            extra_plugins=plugins, extra_parameters=parameters, eicrecon_env=eic_env,
            on_ready=(lambda: publish_correction(mailbox, compact, alignment_config)) if args.mailbox else None)
        if args.mailbox:
            active = json.loads((mailbox / 'active.json').read_text())
            if (active['version'], active['first_sequence']) != (1, 0):
                raise ValueError('MOSAIX mailbox candidate was not activated')
        children = verify(target, parents, geometry, alignment_start)
        # JANA can unfold ready parents in a different order across worker
        # counts. The TF ID and child ordinal are the stable identity.
        stable = [{key: value for key, value in child.items() if key != 'physicsEventNumber'}
                  for child in children]
        if baseline is not None and stable != baseline:
            raise ValueError('PhysicsEvent contents differ across thread counts')
        baseline = stable
        print(f'{threads} threads: verified {len(children)} PhysicsEvents and '
              f'{sum(len(child["seedPaths"]) for child in children)} seeds')
        if args.acts:
            print(f'{threads} threads: verified {verify_tracking(target, children)} resolved ACTS tracks')


if __name__ == '__main__':
    main()

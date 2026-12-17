"""Replay six MXCR inputs and verify the MOSAIX JANA PhysicsEvent children."""

import argparse
from collections import Counter
import json
from math import isclose
from pathlib import Path

from geometry.mosaix import Geometry
from geometry.mosaix.cellid import decode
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


def verify(output, parents, geometry):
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
        if (event['run'], event['timeBasis'], event['triggerIds'], event['tfComplete']) != (
                42, 'nominal_window', [tf + 1, tf + 2], False):
            raise ValueError('Changed parent identity or time basis')
        expected_layers = Counter({layer: 1 for layer in range(6) if pixels(tf, layer)})
        if tf == 4:
            expected_layers[1] += 1
        if Counter(hit['layer'] for hit in event['hits']) != expected_layers:
            raise ValueError('Wrong candidate layer coverage')
        for hit, rec in zip(event['hits'], event['recHits'], strict=True):
            cell = rec['cellID']
            layer, tile, x, z = decode(cell)
            if (cell != parents[tf][4][hit['parentRawHitIndex']][0]
                    or layer != hit['layer'] or (x, z) not in pixels(tf, layer)):
                raise ValueError('Wrong parent hit association')
            expected_position = geometry.pixel_global(layer, tile, x, z)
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build', type=Path, default=Path('build/mosaix-splitting'))
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir()
    geometry = Geometry()
    compact = output / 'mosaix.xml'
    geometry.write_xml(compact)
    export = output / 'export'
    write_fixture(export)
    parent_output = output / 'parents-only'
    run(export, parent_output, args.build)
    parents = [json.loads(line) for line in (parent_output / 'events.jsonl').read_text().splitlines()]
    if len(parents) != 5 or parents[0][4]:
        raise ValueError('Wrong parent count or missing empty parent')
    baseline = None
    for threads in (1, 4):
        target = output / f'threads-{threads}'
        run(export, target, args.build, threads=threads, audit_parent=False,
            extra_plugins=('dd4hep', 'evaluator', 'acts', 'algorithms_init', 'MosaixSplitting', 'MosaixChildAudit'),
            extra_parameters=(f'-Pdd4hep:xml_files={compact}',
                              f'-Pmosaix_child_audit:output={target / "children.jsonl"}'))
        children = verify(target, parents, geometry)
        # JANA can unfold ready parents in a different order across worker
        # counts. The TF ID and child ordinal are the stable identity.
        stable = [{key: value for key, value in child.items() if key != 'physicsEventNumber'}
                  for child in children]
        if baseline is not None and stable != baseline:
            raise ValueError('PhysicsEvent contents differ across thread counts')
        baseline = stable
        print(f'{threads} threads: verified {len(children)} PhysicsEvents')


if __name__ == '__main__':
    main()

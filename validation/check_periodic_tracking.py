"""Static nominal MXTF replay with the beamtest monitoring and alignment audits."""
import argparse
import json
from pathlib import Path
from calibration.reconstruction.mosaix import reconstruct, audit
from geometry.mosaix import Geometry, encode
from validation.check_mosaix_clustering import SWITCH, check_parents, flood_fill
from validation.check_mosaix_integration import verify_monitor


def replay(root, workers, cluster):
    stream = root/'built/frames.jsonl'
    count = json.loads((root/'built/builder.json').read_text())['frames']
    out = root/f'tracks-{workers}-{cluster}'
    out.mkdir()
    Geometry().write_xml(out/'reconstruction.xml', acts_metadata=True)
    reconstruct(Path('build/step1').resolve(), Path('result/libalgorithms_tracking.so').resolve(),
                out, stream, count, 15, workers=workers, extra=[SWITCH+str(cluster)], mxtf=True, monitor=True)
    verify_monitor(out)
    print(audit(out, count)[1], flush=True)
    return sorted((out/'tracks.jsonl').read_text().splitlines())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    geometry = Geometry()
    geometry.write_xml(root/'geometry.xml', acts_metadata=True)
    frames = [json.loads(line) for line in (root/'built/frames.jsonl').read_text().splitlines()[:-1]]
    cases = [(f['hits'], flood_fill(f['hits'])) for f in frames]
    print('Empty TFs', sum(not hits for hits, _ in cases))
    for cluster in (0, 1):
        check_parents(Path('build/step1').resolve(), root, geometry, cluster, cases,
                      f'parents-{cluster}', 4, frames)
        rows = sorted(map(json.loads, (root/f'parents-{cluster}/events.jsonl').read_text().splitlines()))
        for i, (frame, row) in enumerate(zip(frames, rows, strict=True)):
            assert row[:2] == [i, 42]
            assert row[4] == [[encode(*hit[:4]), 1, hit[4]*50_000_000] for hit in frame['hits']]
            assert [t[1] for t in row[6]] == [h[4] for h in frame['hits']]
        one = replay(root, 1, cluster)
        four = replay(root, 4, cluster)
        assert one == four

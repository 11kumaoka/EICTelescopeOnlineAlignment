"""Repeat the offline fits using identical six-hit primaries in every reconstruction."""
import argparse
import json
from pathlib import Path
import struct

import numpy as np

from calibration.alignment.mille import profile, records
from calibration.alignment.versioned_pede import run_pede
from research_common import digest, stage, write_json
from validation.check_mosaix_closure import audit, CASES, LABELS


def extract(binary, destination, by_record, selected):
    """Copy intact double-precision records without recalculating any equations."""
    with binary.open('rb') as src, destination.open('xb') as dst:
        for i in range(len(by_record)):
            header = src.read(4)
            words, = struct.unpack('<i', header)
            if words >= 0 or words % 2:
                raise ValueError('Expected double-precision Mille records')
            payload = src.read(-words*6)
            if len(payload) != -words*6:
                raise ValueError('Truncated record')
            if by_record[i] in selected:
                dst.write(header + payload)
        if src.read(1):
            raise ValueError('Unindexed record')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--closure', type=Path, required=True)
    parser.add_argument('--build', type=Path, required=True)
    args = parser.parse_args()
    root = args.closure.resolve()
    report = json.loads((root/'closure.json').read_text())
    if digest(root/'input.jsonl') != report['input_sha256']:
        raise ValueError('Changed input stream')
    # Only unambiguous inputs: exactly one pixel per layer before reconstruction.
    common = set()
    with (root/'input.jsonl').open() as stream:
        for line in stream:
            if line.startswith('EOS '):
                break
            frame = json.loads(line)['frame']
            if all(sum(len(w['hits']) for w in layer['windows']) == 1 for layer in frame['layers'].values()):
                common.add(frame['index'])
    indices = {}
    for name in CASES:
        case = report['cases'][name]
        by_record, stats = audit(root/name, case['stats']['particles'])
        if stats != case['stats'] or digest(root/name/'mille/v0.bin') != case['binary_sha256']:
            raise ValueError('Changed reconstruction')
        indices[name] = by_record
        common.intersection_update(by_record.values())
    out = stage(root, 'matched')
    write_json(out/'primaries.json', sorted(common))
    result = {}
    for name in CASES:
        folder = stage(out, name)
        binary = folder/'selected.bin'
        extract(root/name/'mille/v0.bin', binary, indices[name], common)
        blocks = [profile(block, list(LABELS)) for block in records(binary)]
        if len(blocks) != len(common) or len(common) < 5:
            raise ValueError('Expected one record per common primary')
        info, rhs, _ = zip(*blocks)
        independent = np.linalg.solve(np.sum(info, axis=0), np.sum(rhs, axis=0))
        fit, status, _ = run_pede(binary, digest(binary), folder, list(LABELS), args.build.resolve(), 120,
                                  {'primary_sha256': digest(out/'primaries.json')})
        values = np.array([fit[k] for k in LABELS])
        np.testing.assert_allclose(values, independent, atol=1e-9, rtol=1e-4)
        if name == 'nominal':
            baseline = values
        expected = np.array([p['expected_mm'] for p in report['cases'][name]['parameters']])
        response = values - baseline
        # With exactly the same observations the response is linear in Y/Z.
        # Allow 1 nm for stored coordinate and printed Pede precision.
        np.testing.assert_allclose(response, expected, atol=1e-6, rtol=0)
        result[name] = dict(pede_status=status[0], fit_mm=values.tolist(), response_mm=response.tolist(),
                            residual_mm=(response-expected).tolist())
        print(name, len(common), 'max differential error [mm]', max(abs(response-expected)))
    write_json(out/'results.json', dict(count=len(common), labels=list(LABELS), fits=result))


if __name__ == '__main__':
    main()

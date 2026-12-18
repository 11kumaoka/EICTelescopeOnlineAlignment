"""Inspect a MOSAIX simulation fit, then explicitly approve its exact candidate SHA-256."""
import argparse
import json
import os
from pathlib import Path
import tempfile
import time

from calibration.alignment.mosaix import LABELS, parse_result
from geometry.mosaix import encode
from research_common import digest


class Stale(ValueError):
    pass


def read(path):
    return json.loads(path.read_text())


def publish(path, value, *, exclusive=False):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode='w') as output:
        temp = Path(output.name)
        json.dump(value, output, indent=2, sort_keys=True, allow_nan=False)
        output.flush()
        os.fsync(output.fileno())
    try:
        if exclusive:
            os.link(temp, path)
        else:
            temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def build_candidate(mailbox, batches, parent, batch):
    stem = f'v{parent}-batch-{batch}'
    job = mailbox/'jobs'/stem
    active = read(mailbox/'active.json')
    if active.get('eos') or active['version'] != parent or (mailbox/f'parent-{parent}.json').exists():
        raise Stale('Parent is no longer available')
    receipt = batches/(stem+'.complete.json')
    binary = batches/(stem+'.mille.dat')
    m = read(receipt)
    fit = read(job/'result.json')
    if (m['schema'] != 'mosaix-versioned-mille-batch-v1' or m['pede_eligible'] is not True
            or m['version'] != parent or m['batch_sequence'] != batch or m['parent_version'] != parent
            or m['accepted_tracks'] != m['batch_size'] or m['accepted_tracks'] != fit['accepted_tracks']):
        raise ValueError('Invalid MOSAIX receipt')
    for key in ('identity', 'run_id', 'run_number', 'snapshot_sha256'):
        if m[key] != active[key]:
            raise Stale('Wrong run, geometry, config or snapshot')
    keys = ('run_id', 'run_number', 'identity', 'parent_version', 'batch_sequence',
            'binary_sha256', 'snapshot_sha256', 'fit_id')
    if any(m[key] != fit[key] for key in keys):
        raise ValueError('Pede lineage mismatch')
    if (fit['status'] not in ('fitted', 'fitted_with_warnings') or fit['rank'] != 8
            or fit['exit_code'] != 0 or fit['applied'] is not False
            or fit['holdout_validated'] is not False):
        raise ValueError('Ineligible fit')
    status = (job/'millepede.end').read_text().split()[0]
    if status != fit['pede_status'] or {'0': 'fitted', '1': 'fitted_with_warnings'}.get(status) != fit['status']:
        raise ValueError('Invalid Pede status')
    if (digest(receipt) != fit['receipt_sha256'] or digest(binary) != fit['binary_sha256']
            or digest(job/'mille.dat') != fit['binary_sha256'] or digest(job/'millepede.res') != fit['res_sha256']):
        raise ValueError('Changed Pede artifact')
    values, errors = parse_result(job/'millepede.res')
    estimates = [dict(label=k, layer=l, axis=a, unit='mm', value=values[k], error=errors[k])
                 for k, (l, a) in LABELS.items()]
    if estimates != fit['estimates'] or {str(k): v for k, v in values.items()} != fit['parameters']:
        raise ValueError('Inconsistent Pede values or errors')
    sensors = read(batches/'surfaces.json')
    if len(sensors) != 72 or len({s['surface'] for s in sensors}) != 72:
        raise ValueError('Expected all 72 DD4hep/ACTS surfaces')
    corrections = []
    for i, sensor in enumerate(sensors):
        layer, tile = divmod(i, 12)
        labels = {'global_'+a.lower(): k for k, (l, a) in LABELS.items() if l == layer}
        if ((sensor['layer'], sensor['tile'], sensor['volume']) != (layer, tile, encode(layer, tile, 0, 0))
                or sensor['labels'] != labels):
            raise ValueError('Invalid DD4hep mapping')
        if labels:
            corrections.append(dict(volume_id=sensor['volume'], rotation_vector_rad=[0., 0., 0.],
                                    translation_mm=[0., values[labels['global_y']], values[labels['global_z']]]))
    return dict(schema='mosaix-simulation-approval-v1', status='awaiting_approval',
                **{key: fit[key] for key in keys}, estimates=estimates, corrections=corrections,
                receipt_sha256=digest(receipt), result_sha256=digest(job/'result.json'),
                res_sha256=fit['res_sha256'], pede_status=status, holdout_validated=False,
                applied=False, manual_approval=False, allow_simulation_warning=False)


def review(mailbox, batches, parent, batch, approve=None, allow_warning=False):
    job = mailbox/'jobs'/f'v{parent}-batch-{batch}'
    path = job/'candidate.json'
    decision = job/'decision.json'
    try:
        candidate = build_candidate(mailbox, batches, parent, batch)
        if approve is None:
            publish(path, candidate)
            return digest(path)
        if digest(path) != approve or candidate != read(path):
            raise ValueError('Review digest or candidate mismatch')
        if candidate['pede_status'] == '1' and not allow_warning:
            raise ValueError('Pede warning requires explicit simulation permission')
        candidate.update(status='approved', manual_approval=True, candidate_sha256=approve,
                         allow_simulation_warning=allow_warning, approved_unix_ns=time.time_ns())
        publish(mailbox/f'parent-{parent}.json', candidate, exclusive=True)
    except (OSError, KeyError, IndexError, TypeError, ValueError) as exc:
        state = 'stale' if isinstance(exc, (Stale, FileExistsError)) else 'rejected'
        if job.is_dir():
            publish(job/f'{state}-{time.time_ns()}.json',
                    dict(status=state, reason=str(exc), applied=False, time_unix_ns=time.time_ns()))
        raise
    publish(decision, candidate)
    return approve


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mailbox', type=Path, required=True)
    parser.add_argument('--batches', type=Path, required=True)
    parser.add_argument('--parent', type=int, required=True)
    parser.add_argument('--batch', type=int, required=True)
    parser.add_argument('--approve', metavar='SHA256')
    parser.add_argument('--allow-simulation-warning', action='store_true')
    args = parser.parse_args()
    if args.allow_simulation_warning and not args.approve:
        parser.error('Warning permission is only valid with --approve')
    print(review(args.mailbox, args.batches, args.parent, args.batch, args.approve,
                 args.allow_simulation_warning))


if __name__ == '__main__':
    main()

"""Prepare a Plane 06 file replay from an explicit, operator-verified wiring table."""
import argparse
import json
from pathlib import Path

from geometry.mosaix.planes import PLANE06
from geometry.mosaix import load_config
from .mxcr import read_header
from .mxtf import check_width


def prepare(directory, number, reference, *, track_plane06=None, require_endpoints=False,
            fit_only=False, tracks_per_batch=None, online=False):
    if type(number) is not int or not 1 <= number < 2**31:
        raise ValueError('Invalid Run Number')
    if online:
        if fit_only or track_plane06 is False:
            raise ValueError('Measured feedback requires six tracking layers and disables post-run fitting')
        if tracks_per_batch is None:
            tracks_per_batch = 50
        if track_plane06 is None:
            require_endpoints = True
    if require_endpoints and track_plane06 is not None:
        raise ValueError('Endpoint selection requires five of six tracking layers')
    if tracks_per_batch is not None and (type(tracks_per_batch) is not int
                                         or not 1 <= tracks_per_batch < 2**31):
        raise ValueError('Invalid accepted track count per batch')
    for name in ('planes.json', 'run.json'):
        if (directory / name).exists():
            raise FileExistsError(directory / name)
    geometry = directory / 'geometry.json'
    order = load_config(geometry).get('daq_planes', [])
    if sorted(order) != sorted(PLANE06):
        raise ValueError('Expected Plane 06 geometry')
    rows = json.loads((directory / 'wiring.json').read_text())
    if not isinstance(rows, list) or any(not isinstance(row, dict) or
                                         type(row.get('plane')) is not int for row in rows):
        raise ValueError('Expected one row per DAQ plane')
    if sorted(row['plane'] for row in rows) != sorted(PLANE06):
        raise ValueError('Expected exactly planes 00, 01, 02, 06, 03, 04')
    plan = dict(daq_planes=order, active_layers=list(range(6)), sources=[], layers=[])
    paths = set()
    for row in rows:
        plane = row['plane']
        path = (directory / row['file']).resolve(strict=True)
        if not path.is_file() or path in paths:
            raise ValueError(f'Plane {plane}: missing or repeated input file')
        paths.add(path)
        tiles = row['gta_to_logical_tile']
        if (not isinstance(tiles, list) or any(type(i) is not int for i in tiles)
                or sorted(tiles) != list(range(12))):
            raise ValueError(f'Plane {plane}: supply 12 tile IDs in GTA order')
        with path.open('rb') as stream:
            header = read_header(stream)
        chip = row['chip']
        if not isinstance(chip, str) or not chip or chip != header.metadata.get('source', {}).get('chip_name'):
            raise ValueError(f'Plane {plane}: verify chip name against MXCR header')
        check_width(plane, header.clock_hz, header.sync_interval_cycles, 50_000_000)
        endpoint = f'tcp://127.0.0.1:{5600 + plane}'
        plan['sources'].append(dict(plane=plane, file=str(path), chip=chip,
                                    endpoint=endpoint, method='connect'))
        layer = dict(plane=plane, endpoint=endpoint, gta_to_logical_tile=tiles)
        if 'active_gta' in row or 'zero_suppression' in row:
            active = row.get('active_gta')
            if (not isinstance(active, list) or not active or
                    any(type(i) is not int or not 0 <= i < 12 for i in active)
                    or len(set(active)) != len(active) or type(row.get('zero_suppression')) is not bool):
                raise ValueError(f'Plane {plane}: verify active GTA and zero suppression')
            layer.update(active_gta=active, zero_suppression=row['zero_suppression'])
        plan['layers'].append(layer)
    if sum('active_gta' in layer for layer in plan['layers']) not in (0, 6):
        raise ValueError('Provide hit-correlation settings on all planes or none')
    repo = Path(__file__).resolve().parents[1]
    config = json.loads((repo / 'calibration/config/mosaix_run_example.json').read_text())
    config['run_number'] = number
    # Keep Plane 06 in readout and monitoring, including as a possible reference.
    if track_plane06 is None:
        config['alignment']['min_layers'] = 5
        if require_endpoints:
            config['alignment']['require_endpoints'] = True
    elif not track_plane06:
        config['tracking']['layers'] = [i for i, plane in enumerate(order) if plane != 6]
    if online:
        config['alignment'].update(online=True, mode='xyzrxyz', fixed_layers=[])
    if fit_only:
        config['alignment']['fit_only'] = True
    if tracks_per_batch is not None:
        config['alignment']['accepted_tracks_per_batch'] = tracks_per_batch
    config['geometry']['config'] = str(geometry)
    config['monitoring'].update(reference_layer=order.index(reference), builder_acquisition=True)
    for name, value in [('planes', plan), ('run', config)]:
        with (directory / (name + '.json')).open('x') as stream:
            print(json.dumps(value, indent=2), file=stream)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--run-number', type=int, required=True)
    parser.add_argument('--reference-plane', type=int, choices=PLANE06, default=0)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--track-plane06', action='store_true', default=None,
                       help='Require all six layers for alignment instead of any five')
    modes.add_argument('--monitor-only-plane06', dest='track_plane06', action='store_false',
                       help='Exclude Plane 06 from tracking and alignment')
    modes.add_argument('--require-endpoints', action='store_true',
                       help='Require five or six measurements including L0 and L5')
    parser.add_argument('--online', action='store_true',
                        help='Measured quality-gated XYZ/RxRyRz on all layers, 50 accepted tracks by default')
    parser.add_argument('--fit-only', action='store_true',
                        help='Fit verified complete batches after the run without changing geometry')
    parser.add_argument('--tracks-per-batch', type=int, help='Accepted alignment tracks per batch')
    args = parser.parse_args()
    try:
        prepare(args.directory.resolve(), args.run_number, args.reference_plane,
                track_plane06=args.track_plane06, require_endpoints=args.require_endpoints,
                fit_only=args.fit_only, tracks_per_batch=args.tracks_per_batch, online=args.online)
    except (ValueError, OSError, KeyError, TypeError) as error:
        parser.error(str(error))

"""Resolve one physical DAQ wiring plan for the MXCR sender and TF builder."""
import re
from pathlib import Path

from geometry.mosaix.cellid import LAYERS, TILES
from geometry.mosaix.planes import plane_order
from mosaixReplayer.mxcr import read_header
from mosaixReplayer.mxcr_tf import layer_ids
from mosaixReplayer.mxtf import check_width


def _per_plane(value, planes, key):
    """Lists follow beam order. JSON maps explicitly name the physical planes."""
    if key in ('active_gta', 'gta_to_logical_tile') and isinstance(value, list) and all(
            type(i) is int for i in value):
        return [value] * len(planes)
    if key == 'zero_suppression' and type(value) is bool:
        return [value] * len(planes)
    if isinstance(value, dict):
        if any(not str(k).isascii() or not str(k).isdigit() for k in value):
            raise ValueError(f'Invalid DAQ plane in inputs.{key}')
        mapped = {int(k): v for k, v in value.items()}
        if len(mapped) == len(value) and set(mapped) == set(planes):
            return [mapped[p] for p in planes]
    elif isinstance(value, list) and len(value) == len(planes):
        return value
    elif isinstance(value, str) and key in ('files', 'endpoint'):
        return [value] * len(planes)
    raise ValueError(f'Expected inputs.{key} for DAQ planes {list(planes)}')


def _expand(pattern, **variables):
    if not isinstance(pattern, str) or not pattern.strip():
        raise ValueError('Expected a nonempty MXCR file or endpoint pattern')
    try:
        return pattern.format(**variables)
    except (KeyError, AttributeError, IndexError, ValueError) as error:
        raise ValueError(f'Invalid MXCR pattern {pattern!r}: {error}') from error


def _readout(plane, tiles, suppressed, header=None):
    configured = header.configured_tiles if header else None
    if tiles is None:
        tiles = list(configured) if configured is not None else list(range(TILES))
    if (not isinstance(tiles, list) or not tiles or any(type(t) is not int or not 0 <= t < TILES for t in tiles)
            or len(set(tiles)) != len(tiles) or configured is not None and set(tiles) != set(configured)):
        raise ValueError(f'Plane {plane}: invalid or mismatched active_gta')
    if header:
        for metadata in (header.metadata, header.metadata['acquisition']):
            if 'zero_suppression' in metadata:
                if suppressed is not None and metadata['zero_suppression'] is not suppressed:
                    raise ValueError(f'Plane {plane}: conflicting zero_suppression')
                suppressed = metadata['zero_suppression']
    if suppressed is not None and type(suppressed) is not bool:
        raise ValueError(f'Plane {plane}: expected boolean zero_suppression')
    return dict(active_gta=list(tiles), zero_suppression=suppressed or False)


def resolve_inputs(config: dict, base: Path, geometry: dict, run_number: int, *,
                   live=False, active_layers=None, integration_window_ps=50_000_000) -> dict:
    """Build planes.json without changing source files. Relative paths use the config directory."""
    allowed = {'files', 'endpoint', 'first_port', 'chips', 'gta_to_logical_tile', 'active_gta', 'zero_suppression'}
    if not isinstance(config, dict) or config.keys() - allowed:
        raise ValueError(f'Expected inputs with keys from {sorted(allowed)}')
    if type(run_number) is not int or not 0 < run_number < 2**32:
        raise ValueError('Expected a positive uint32 run number')
    if type(integration_window_ps) is not int or integration_window_ps <= 0:
        raise ValueError('Expected a positive integration_window_ps')
    active = layer_ids(range(LAYERS) if active_layers is None else active_layers)
    if len(active) < LAYERS and 'daq_planes' in geometry:
        raise ValueError('Mapped geometry requires all six active layers')
    mapped = len(active) == LAYERS
    planes = plane_order(geometry.get('daq_planes', list(active))) if mapped else active
    port = config.get('first_port', 5600)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError('Invalid inputs.first_port')
    endpoints = _per_plane(config.get('endpoint', 'tcp://127.0.0.1:{port}'), planes, 'endpoint')
    identity = list(range(TILES))
    unset = [None] * len(planes)
    tiles = _per_plane(config.get('gta_to_logical_tile', identity), planes, 'gta_to_logical_tile')
    active_gta = _per_plane(config.get('active_gta', unset), planes, 'active_gta')
    suppressed = _per_plane(config.get('zero_suppression', unset), planes, 'zero_suppression')
    result = dict(active_layers=list(active), layers=[])
    if mapped:
        result['daq_planes'] = list(planes)
    chips = _per_plane(config.get('chips', unset), planes, 'chips')
    expected = [chip for chip in chips if chip is not None]
    if (any(not isinstance(chip, str) or not chip.strip() for chip in expected)
            or len(set(expected)) != len(expected)):
        raise ValueError('Expected distinct nonempty chip names')
    if not live:
        files = _per_plane(config.get('files'), planes, 'files')
        result['sources'] = []

    sockets, paths, names = set(), set(), set()
    for i, (layer, plane) in enumerate(zip(active, planes)):
        variables = dict(run=run_number, plane=plane, layer=layer, port=port + layer)
        endpoint = _expand(endpoints[i], **variables)
        target = re.fullmatch(r'tcp://([^:/\s]+):([1-9][0-9]{0,4})', endpoint)
        if (not target or int(target[2]) > 65535 or endpoint in sockets
                or not live and target[1] in ('*', '0.0.0.0')):
            raise ValueError(f'Invalid or duplicate MXCR endpoint {endpoint!r}')
        sockets.add(endpoint)
        mapping = tiles[i]
        if (not isinstance(mapping, list) or any(type(t) is not int for t in mapping)
                or sorted(mapping) != identity):
            raise ValueError(f'Plane {plane}: expected a GTA permutation of {identity}')
        row = dict(plane=plane) if mapped else dict(layer=layer)
        receiver = dict(row, endpoint=endpoint, gta_to_logical_tile=list(mapping))
        result['layers'].append(receiver)
        if live:
            if chips[i] is not None:
                receiver['expected_chip'] = chips[i]
            receiver.update(_readout(plane, active_gta[i], suppressed[i]))
            continue
        path = (base / Path(_expand(files[i], **variables)).expanduser()).resolve()
        if not path.is_file() or path in paths:
            raise ValueError(f'Plane {plane}: missing or duplicate MXCR file {path}')
        paths.add(path)
        with path.open('rb') as stream:
            header = read_header(stream)
        check_width(layer, header.clock_hz, header.sync_interval_cycles, integration_window_ps)
        receiver.update(_readout(plane, active_gta[i], suppressed[i], header))
        source = header.metadata.get('source')
        chip = source.get('chip_name') if isinstance(source, dict) else None
        if not isinstance(chip, str) or not chip.strip() or chip in names:
            raise ValueError(f'Plane {plane}: missing or duplicate chip name in {path}')
        if chips[i] is not None and chip != chips[i]:
            raise ValueError(f'Plane {plane}: expected chip {chips[i]!r}, found {chip!r} in {path}')
        names.add(chip)
        result['sources'].append(dict(row, file=str(path), chip=chip, endpoint=endpoint, method='connect'))
    return result

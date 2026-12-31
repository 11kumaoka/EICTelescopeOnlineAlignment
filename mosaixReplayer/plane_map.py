"""Translate DAQ input identities once, before decoding or synchronizing MXCR."""
from geometry.mosaix.planes import plane_order
from .mxcr_tf import layer_ids


def logical_rows(config, key):
    rows = config[key]
    if 'daq_planes' not in config:
        if any('plane' in row for row in rows):
            raise ValueError('Physical plane inputs require daq_planes in beam order')
        return rows
    geometry = plane_order(config['daq_planes'])
    active = layer_ids(config.get('active_layers', range(len(geometry))))
    if 'plane_to_layer' in config or active[-1] >= len(geometry):
        raise ValueError('Use one DAQ assignment covering all active geometry layers')
    order = tuple(geometry[i] for i in active)
    physical = {}
    for row in rows:
        plane = row.get('plane')
        if (type(plane) is not int or plane not in order or plane in physical
                or 'layer' in row or 'source_plane' in row):
            raise ValueError(f'Unexpected, duplicate or already mapped DAQ plane: {plane}')
        physical[plane] = row
    if len(physical) != len(order):
        raise ValueError('Missing DAQ planes: ' + str(sorted(set(order) - physical.keys())))
    # A swapped socket in a shared plan would silently put hits on the wrong sensor.
    other = 'sources' if key == 'layers' else 'layers'
    if other in config:
        pairs = [(row.get('plane'), row.get('endpoint')) for row in config[other]]
        expected = {(p, physical[p]['endpoint']) for p in order}
        if len(pairs) != len(order) or set(pairs) != expected:
            raise ValueError('DAQ plane endpoints differ between sources and layers')
    # The endpoint, chip, raw file, GTA permutation and timing settings stay together.
    return [dict(physical[p], layer=i) for i, p in zip(active, order)]


def check_chip(layer, header, expected):
    if expected is not None:
        source = header.metadata.get("source")
        if not isinstance(source, dict) or source.get("chip_name") != expected:
            raise ValueError(f"Layer {layer}: expected MXCR chip {expected!r}")

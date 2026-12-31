"""Project one published DirectTFBuilder parent onto the common MXTF coordinates."""

from .mxcr_tf import LEGACY_LAYERS, SCHEMA, layer_ids


def wire_frame(index, hits, active):
    """The MXTF schema omits the mask only for the original logical layers 0..5."""
    result = dict(timeframe_id=index, hits=hits)
    mask = sum(1 << layer for layer in active)
    if mask != (1 << len(LEGACY_LAYERS)) - 1:
        result['active_layer_mask'] = mask
    return result


def receiver_width(ready, endpoint, run):
    """Use the live receiver's configuration, including for empty TFs."""
    if (ready['schema'] != 'telescope-zmq-source-ready-v1' or ready['protocol'] != 'ack-v3'
            or ready['payload_encoding'] != 'mxtf-flatbuffers'
            or ready['flatbuffer_identifier'] != 'MXTF'
            or ready['advertised_endpoint'] != endpoint or ready['run_number'] != run):
        raise ValueError('MXTF receiver mode, endpoint or run number mismatch')
    width = ready['integration_window_ps']
    if type(width) is not int or width <= 0:
        raise ValueError('Invalid receiver integration_window_ps')
    return width


def check_width(layer, hz, cycles, width_ps):
    # Cross multiplication rejects fractional picoseconds without rounding.
    if (type(hz) is not int or type(cycles) is not int or hz <= 0 or cycles <= 0
            or cycles * 10**12 != hz * width_ps):
        raise ValueError(f'Layer {layer}: {cycles}/{hz} s differs from EICrecon {width_ps} ps')


def project(parent, width_ps):
    if parent['schema'] != SCHEMA or parent['time_basis'] != 'nominal_window':
        raise ValueError('Expected direct MXCR nominal-window parent')
    frame = parent['frame']
    layers = frame['layers']
    active = layer_ids(frame.get('active_layers', LEGACY_LAYERS))
    if set(layers) != {f'layer{i}' for i in active}:
        raise ValueError('MXTF requires exactly the configured layer boundaries')
    origin = min(info['window_begin'] - info['first_trigger_window'] for info in layers.values())
    hits = []
    for layer in active:
        info = layers[f'layer{layer}']
        check_width(layer, info['clock_hz'], info['sync_interval_cycles'], width_ps)
        if info['calibration_offset_ps'] != 0:
            raise ValueError(f'Layer {layer}: nonzero calibration_offset_ps unsupported in MXTF')
        first, begin, end = (info[k] for k in ('first_trigger_window', 'window_begin', 'window_end'))
        if not first <= begin <= end:
            raise ValueError(f'Layer {layer}: invalid TF boundaries')
        for window in info['windows']:
            absolute = window['absolute_window']
            relative = window['relative_window']
            if not begin <= absolute < end or relative != absolute - first:
                raise ValueError(f'Layer {layer}: inconsistent Window assignment')
            index = relative - origin
            if not 0 <= index < 2**32:
                raise ValueError(f'Layer {layer}: MXTF window outside uint32')
            for field in ('hits', 'late_hits'):
                for hit in window[field]:
                    hits.append([layer, hit['tile'], hit['pixel_x'], hit['pixel_z'], index])
    return wire_frame(frame['index'], hits, active)

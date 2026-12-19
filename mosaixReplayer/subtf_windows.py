"""Builder-side Integration Window accounting, independent of MXTF hit projection."""
import json
import sys

from .mxcr_tf import SCHEMA, layer_ids

FORMAT = 'mosaix-subtf-windows-v1'


def interval(begin, end):
    # Corrected hit-correlation coordinates may be signed.
    if type(begin) is int and type(end) is int and end >= begin:
        return end - begin
    return None


def record(parent, active, run_number, run_id):
    frame = parent['frame']
    if parent['schema'] == SCHEMA:
        mode = 'periodic-trigger'
        sync = dict(trigger_ids=frame['trigger_ids'], publication=frame['publication'],
                    has_late_data=frame['has_late_data'], occupancy=frame['occupancy'])
        sources = {i: frame['layers'].get(f'layer{i}', {}) for i in active}
    elif parent['schema'] == 'mosaix-hit-tf-audit-v1':
        mode = 'hit-correlation'
        sync = dict(calibration_id=frame['calibration_id'], partial=frame['partial'])
        sources = {c['layer']: c for c in frame['coverage']}
    else:
        raise ValueError('Unsupported TF builder schema')
    layers = []
    for i in layer_ids(active):
        data = sources.get(i, {})
        if mode == 'periodic-trigger':
            begin, end = data.get('window_begin'), data.get('window_end')
            quality = dict(issues=data.get('issues'))
        else:
            begin, end = data.get('begin'), data.get('end')
            # Missing/suppressed entries count (window, tile) pairs, NOT windows.
            quality = {key + '_pairs': len(data[key]) if key in data else None
                       for key in ('missing', 'suppressed_or_unknown')}
        layers.append(dict(layer_id=i, window_begin=begin, window_end=end,
                           n_window=interval(begin, end), quality=quality))
    return dict(schema=FORMAT, run_id=run_id, run_number=run_number, timeframe_id=frame['index'],
                mode=mode, sync=sync, active_layer_mask=sum(1 << i for i in active), layers=layers)


class WindowLog:
    """One flushed JSON line per published TF. Never interrupt transport for a log I/O error."""
    def __init__(self, stack, path, active, run_number, run_id):
        self.active, self.number, self.run_id = active, run_number, run_id
        self.stream = None
        try:
            self.stream = path.open('xb', buffering=0)
            stack.callback(self.stream.close)
        except OSError as exc:
            self.disable(exc)

    def disable(self, error):
        print(f'Window monitoring disabled: {error}', file=sys.stderr, flush=True)
        self.stream = None

    def append(self, parent):
        if self.stream is None:
            return
        try:
            row = record(parent, self.active, self.number, self.run_id)
            payload = (json.dumps(row, separators=(',', ':'), allow_nan=False) + '\n').encode()
            if self.stream.write(payload) != len(payload):
                raise OSError('Incomplete window log write')
        except (OSError, ValueError, TypeError, KeyError) as exc:
            self.disable(exc)

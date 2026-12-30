"""Record the origin discarded by MXTF projection, before the sender sees each TF."""
import json
import sys


class AcquisitionLog:
    def __init__(self, stack, output, run, run_id):
        self.identity = dict(run_number=run, run_id=run_id)
        self.first = None
        self.stream = None
        try:
            self.stream = stack.enter_context((output / 'acquisition.jsonl').open('x', buffering=1))
        except OSError as exc:
            print(f'Acquisition log unavailable: {exc}', file=sys.stderr)

    def append(self, parent):
        if self.stream is None:
            return
        try:
            frame = parent['frame']
            if 'coverage' in frame:
                # FixedTFBuilder projects corrected windows relative to frame.begin.
                if self.first is None:
                    self.first = frame['begin']
                offset = frame['begin'] - self.first
                # A partial final TF can be padded up to frame.end. Count
                # only acquisition time actually covered by a plane.
                end = max((c['end'] for c in frame['coverage'] if c['end'] > c['begin']),
                          default=frame['begin']) - self.first
            else:
                # Same origin as mxtf.project, including unequal trigger intervals.
                offset = min(v['window_begin'] - v['first_trigger_window']
                             for v in frame['layers'].values())
                end = min(v['window_end'] - v['first_trigger_window']
                          for v in frame['layers'].values())
            row = dict(self.identity, timeframe_id=frame['index'], offset=offset, end_offset=end)
            print(json.dumps(row, separators=(',', ':')), file=self.stream, flush=True)
        except (KeyError, ValueError, TypeError, OSError) as exc:
            self.stream = None
            print(f'Acquisition log disabled: {exc}', file=sys.stderr)

"""Stream the fixed offline timing model over a Composer run."""

from dataclasses import dataclass
from fractions import Fraction
from heapq import merge
from pathlib import Path
import re

from simulation._timing_reference.timing_model import (
    CONFIG_SCHEMA, OBSERVATION_SCHEMA, ClockDomain, counter_modulus, integer,
)


REFERENCE_COMMIT = '44e8d6777a52ae862fca431f23fa9db36238838d'
DEFAULT_CONFIG = Path(__file__).with_name('config') / 'timeframe_timing_assumed.json'
INT64_MIN = -(1 << 63)
INT64_MAX = (1 << 63) - 1
UINT64_MAX = (1 << 64) - 1
_CLOCK_FIELDS = {'source_id', 'nominal_hz', 'width_bits', 'drift_ppb', 'phase_ps',
                 'initial_counter', 'counter_resets'}
_BOARD_FIELDS = {'period_ticks', 'periodic_counter_bits', 'physics_counter_bits'}
_SENSOR_FIELDS = {'sync_period_ticks', 'sync_phase_ticks', 'window_counter_bits',
                  'trigger_counter_bits', 'missed_periodic_ids'}


def _int64(value, name, minimum=INT64_MIN):
    integer(value, name, minimum)
    if value > INT64_MAX:
        raise ValueError(f'{name} exceeds signed int64')
    return value


def _uint64(value, name):
    integer(value, name, 0)
    if value > UINT64_MAX:
        raise ValueError(f'{name} exceeds unsigned int64')
    return value


def _fields(mapping, name, required, optional=()):
    if not isinstance(mapping, dict):
        raise ValueError(f'{name} must be an object')
    missing = required - mapping.keys()
    unknown = mapping.keys() - required - set(optional)
    if missing or unknown:
        raise ValueError(f'{name} fields missing {sorted(missing)} or unsupported {sorted(unknown)}')


def _clock(config, extra, optional=()):
    required = {'source_id', 'nominal_hz', 'width_bits'} | extra
    _fields(config, 'clock', required, (_CLOCK_FIELDS | set(optional)) - required)
    name = config['source_id']
    if not isinstance(name, str) or re.fullmatch(r'[A-Za-z0-9_-]+', name) is None:
        raise ValueError('source_id must contain only letters, digits, underscores or hyphens')
    _uint64(config['nominal_hz'], 'nominal_hz')
    _int64(config.get('phase_ps', 0), 'phase_ps')
    resets = config.get('counter_resets', [])
    if not isinstance(resets, list):
        raise ValueError('counter_resets must be a list of timestamp-only resets')
    for reset in resets:
        _fields(reset, 'timestamp reset', {'time_ps'}, {'value'})
        _int64(reset['time_ps'], 'reset time_ps', 0)
    return ClockDomain.from_config(config)


def _check_period(ticks, clock, name):
    integer(ticks, name, 1)
    if Fraction(ticks) / clock.ticks_per_ps < 1:
        raise ValueError(f'{name} must span at least one integer ps')
    return _uint64(ticks, name)


def _check_clock_extent(clock, stop_ps):
    _int64(stop_ps + clock.phase_ps, 'clock sample time plus phase')
    if any(reset.time_ps > stop_ps for reset in clock.resets):
        raise ValueError('Timestamp reset lies after the timing run extent')


@dataclass(frozen=True)
class Window:
    source_id: str
    index: int
    start_ps: int
    end_ps: int
    partial_at_start: bool
    partial_at_end: bool


@dataclass(frozen=True)
class _Sensor:
    clock: ClockDomain
    period: int
    phase: int
    window_modulus: int
    trigger_modulus: int
    missed: frozenset[int]

    def window_at(self, source, time_ps, stop_ps):
        tick = self.clock.oscillator_ticks(time_ps)
        index = _int64((tick - self.phase) // self.period, 'physical window index')
        start_tick = self.phase + index * self.period
        start = _int64(self.clock.time_of_oscillator_tick(start_tick), 'window start')
        end = _int64(self.clock.time_of_oscillator_tick(start_tick + self.period), 'window end')
        # The reference considers a window open before t=0 partial even if
        # ceiling quantization rounded its leading edge up to t=0.
        partial_start = start < 0 or (start == 0 and start_tick < self.clock.ticks_per_ps * self.clock.phase_ps)
        return Window(source, index, start, end, partial_start, end > stop_ps)


class TimingPlan:
    """Configure independent oscillators and one shared periodic source.

    With no override the reference's frame_count specifies the number of board
    intervals. For a Composer run, use its independent extent and retain only
    board markers and SYNC edges through that time, inclusive of the end.
    """

    def __init__(self, config, stop_ps=None):
        _fields(config, 'timing configuration',
                {'schema', 'profile', 'assumed_configuration', 'frame_count', 'board', 'sensors'},
                {'description', 'physics_triggers'})
        if (config['schema'] != CONFIG_SCHEMA or config['profile'] != 'assumed'
                or config['assumed_configuration'] is not True):
            raise ValueError('Use the assumed timing reference schema and profile')
        count = _int64(config['frame_count'], 'frame_count', 1)
        board = config['board']
        self._board = _clock(board, _BOARD_FIELDS)
        self.board_id = board['source_id']
        self._board_period = _check_period(board['period_ticks'], self._board, 'period_ticks')
        self._periodic_modulus = counter_modulus(board['periodic_counter_bits'], 'periodic_counter_bits')
        self._physics_modulus = counter_modulus(board['physics_counter_bits'], 'physics_counter_bits')
        if stop_ps is None:
            stop_ps = self._board.time_of_elapsed_tick(count * self._board_period)
        self.stop_ps = _int64(stop_ps, 'timing run end', 1)
        _check_clock_extent(self._board, self.stop_ps)
        elapsed_ticks = self._board.oscillator_ticks(self.stop_ps) - self._board.oscillator_ticks(0)
        self._last_marker = elapsed_ticks // self._board_period
        sensors = config['sensors']
        if not isinstance(sensors, list) or not sensors:
            raise ValueError('sensors must be a nonempty list of clock configurations')
        self._sensors = {}
        for item in sensors:
            clock = _clock(item, _SENSOR_FIELDS - {'missed_periodic_ids'}, {'missed_periodic_ids'})
            source = item['source_id']
            if source == self.board_id or source in self._sensors:
                raise ValueError('source_id values must be unique')
            _check_clock_extent(clock, self.stop_ps)
            period = _check_period(item['sync_period_ticks'], clock, 'sync_period_ticks')
            phase = integer(item['sync_phase_ticks'], 'sync_phase_ticks', 0)
            if phase >= period:
                raise ValueError('sync_phase_ticks must be smaller than sync_period_ticks')
            window = counter_modulus(item['window_counter_bits'], 'window_counter_bits')
            trigger = counter_modulus(item['trigger_counter_bits'], 'trigger_counter_bits')
            missed = item.get('missed_periodic_ids', [])
            if not isinstance(missed, list):
                raise ValueError('missed_periodic_ids must be a list')
            for pulse in missed:
                integer(pulse, 'missed_periodic_id', 0)
                if pulse > self._last_marker:
                    raise ValueError('Missed pulse index lies outside this run')
            if len(missed) != len(set(missed)):
                raise ValueError('Missed pulse indices must be unique')
            sensor = _Sensor(clock, period, phase, window, trigger, frozenset(missed))
            sensor.window_at(source, 0, self.stop_ps)
            sensor.window_at(source, self.stop_ps - 1, self.stop_ps)
            self._sensors[source] = sensor
        self.sensor_ids = tuple(self._sensors)
        self.source_ids = (self.board_id, *self.sensor_ids)
        self._sources = (self._describe(board, 'board'),
                         *(self._describe(item, 'sensor') for item in sensors))

        physics = config.get('physics_triggers', [])
        if not isinstance(physics, list):
            raise ValueError('physics_triggers must be a list of explicit time/pattern pairs')
        events = []
        for index, item in enumerate(physics):
            _fields(item, 'physics trigger', {'time_ps', 'pattern'})
            time = _int64(item['time_ps'], 'physics time_ps', 0)
            pattern = _uint64(item['pattern'], 'physics pattern')
            if time >= self.stop_ps:
                raise ValueError('Physics triggers must lie in [0, timing run end)')
            events.append((time, 4, self.board_id, index, 'physics_trigger',
                           {'pattern': pattern, 'input_index': index}))
        self._physics = tuple(sorted(events))

    @staticmethod
    def _describe(item, kind):
        fields = _BOARD_FIELDS if kind == 'board' else _SENSOR_FIELDS - {'sync_phase_ticks', 'missed_periodic_ids'}
        return {'source_id': item['source_id'], 'kind': kind, 'nominal_hz': item['nominal_hz'],
                'timestamp_counter_bits': item['width_bits'],
                **{name: item[name] for name in sorted(fields)}}

    def acquisition_config(self):
        """Nominal source metadata suitable for the observation consumer."""
        return {'schema': 'simulation-timing-acquisition-v1',
                'sources': [dict(source) for source in self._sources]}

    def window_for(self, source_id, time_ps):
        """Return the physical half-open sensor window containing time_ps."""
        _int64(time_ps, 'window lookup time', 0)
        if time_ps >= self.stop_ps:
            raise ValueError('Window lookup must lie in [0, timing run end)')
        if source_id not in self._sensors:
            raise ValueError(f'Unknown sensor source {source_id!r}')
        return self._sensors[source_id].window_at(source_id, time_ps, self.stop_ps)

    def window_position(self, source_id, time_ps):
        """Return the containing window and the integer oscillator tick within it."""
        window = self.window_for(source_id, time_ps)
        sensor = self._sensors[source_id]
        tick = sensor.clock.oscillator_ticks(time_ps)
        return window, tick - (sensor.phase + window.index * sensor.period)

    def periodic_times(self):
        """Yield board pulse times through the run end, including startup."""
        for marker in range(self._last_marker + 1):
            yield self._board.time_of_elapsed_tick(marker * self._board_period)

    def _periodics(self):
        sources = sorted(self._sensors.items())
        for marker, time in enumerate(self.periodic_times()):
            yield time, 1, self.board_id, 0, 'periodic_trigger', {'board_periodic_id': marker}
            for source, sensor in sources:
                yield time, 2, source, 0, 'periodic_trigger', {
                    'board_periodic_id': marker, 'received': marker not in sensor.missed,
                }

    def _sync_boundaries(self, source, sensor):
        initial = sensor.window_at(source, 0, self.stop_ps)
        first = initial.index + initial.partial_at_start
        last_tick = sensor.clock.oscillator_ticks(self.stop_ps)
        last = _int64((last_tick - sensor.phase) // sensor.period, 'last SYNC index')
        for index in range(first, last + 1):
            tick = sensor.phase + index * sensor.period
            yield sensor.clock.time_of_oscillator_tick(tick), 3, source, 0, 'sync_boundary', {
                'true_window_index': index,
            }

    def _resets(self, source, clock):
        for reset in clock.resets:
            yield reset.time_ps, 0, source, 0, 'counter_reset', {'reset_value': reset.value}

    def _events(self):
        initial = []
        for source, sensor in sorted(self._sensors.items()):
            window = sensor.window_at(source, 0, self.stop_ps)
            initial.append((0, 0, source, 1, 'initial_window_state', {
                'true_window_index': window.index, 'start_time_ps': window.start_ps,
                'end_time_ps': window.end_ps, 'partial_at_start': window.partial_at_start,
            }))
        clocks = [(self.board_id, self._board)]
        clocks.extend((source, sensor.clock) for source, sensor in self._sensors.items())
        return merge(self._periodics(), self._physics, initial,
                     *(self._resets(source, clock) for source, clock in clocks),
                     *(self._sync_boundaries(source, sensor) for source, sensor in self._sensors.items()))


class TimingCursor:
    """Monotonic observation sequence and local receive counts across entries."""

    def __init__(self, plan, *, observe_resets=False):
        self.plan = plan
        self.observe_resets = observe_resets
        self._events = iter(plan._events())
        self._pending = next(self._events, None)
        self._time_ps = -1
        self._sequences = dict.fromkeys(plan.source_ids, 0)
        self._received = dict.fromkeys(plan.sensor_ids, 0)
        self._physics_count = 0
        self._truth_count = 0

    def _observation(self, source, kind, counter):
        sequence = _uint64(self._sequences[source], 'source observation sequence')
        self._sequences[source] += 1
        return {'schema': OBSERVATION_SCHEMA, 'source_id': source, 'sequence': sequence,
                'kind': kind, 'clock_counter': counter}

    def advance_through(self, time_ps):
        """Yield (observation or None, truth) through time_ps. Exhaust before DATA."""
        _int64(time_ps, 'timing cursor time', 0)
        if not self._time_ps <= time_ps <= self.plan.stop_ps:
            raise ValueError('Timing cursor cannot move backward or outside the run')
        while self._pending is not None and self._pending[0] <= time_ps:
            event = self._pending
            self._pending = next(self._events, None)
            self._time_ps = event[0]
            yield self._record(event)
        self._time_ps = max(self._time_ps, time_ps)

    def _record(self, event):
        time_ps, _, source, _, kind, payload = event
        sensor = self.plan._sensors.get(source)
        clock = self.plan._board if sensor is None else sensor.clock
        sample = clock.sample(time_ps)
        truth = {
            'truth_event_index': _uint64(self._truth_count, 'timing truth index'),
            'truth_time_ps': time_ps, 'source_id': source, 'kind': kind, **payload,
            'clock_counter': sample.raw_counter, 'unwrapped_counter': sample.unwrapped_counter,
            'true_wrap_count': sample.true_wrap_count, 'true_counter_epoch': sample.true_counter_epoch,
            'observation_sequence': None,
        }
        self._truth_count += 1
        if kind == 'counter_reset' and self.observe_resets:
            # The simulation observes both register values on the same oscillator edge.
            # Before the reset, account for an oscillator tick on the reset edge itself.
            before = clock.initial_counter
            if time_ps:
                previous_ps = time_ps - 1
                advance = clock.oscillator_ticks(time_ps) - clock.oscillator_ticks(previous_ps)
                before = (clock.sample(previous_ps).raw_counter + advance) % clock.modulus
            record = self._observation(source, kind, sample.raw_counter)
            record['previous_clock_counter'] = before
            truth['observation_sequence'] = record['sequence']
            return record, truth
        if kind in ('counter_reset', 'initial_window_state') or payload.get('received') is False:
            return None, truth
        record = self._observation(source, kind, sample.raw_counter)
        if kind == 'periodic_trigger':
            if sensor is None:
                record['periodic_id'] = payload['board_periodic_id'] % self.plan._periodic_modulus
            else:
                self._received[source] += 1
                record['local_trigger_count'] = self._received[source] % sensor.trigger_modulus
                truth['true_received_trigger_count'] = self._received[source]
        elif kind == 'sync_boundary':
            record['local_sync_count'] = payload['true_window_index'] % sensor.window_modulus
        elif kind == 'physics_trigger':
            self._physics_count += 1
            record.update(physics_count=self._physics_count % self.plan._physics_modulus,
                          pattern=payload['pattern'])
            truth['true_physics_count'] = self._physics_count
        truth['observation_sequence'] = record['sequence']
        return record, truth

    def data_record(self, window):
        """Allocate a DATA sequence at the close of a complete physical window."""
        if (window.partial_at_start or window.partial_at_end or window.end_ps != self._time_ps
                or (self._pending is not None and self._pending[0] <= self._time_ps)
                or self.plan.window_for(window.source_id, window.end_ps - 1) != window):
            raise ValueError('DATA requires a complete window at the current closing edge')
        source = window.source_id
        sensor = self.plan._sensors[source]
        record = self._observation(source, 'pixel_data', sensor.clock.sample(window.end_ps).raw_counter)
        record.update(local_sync_count=window.index % sensor.window_modulus,
                      local_trigger_count=self._received[source] % sensor.trigger_modulus)
        return record

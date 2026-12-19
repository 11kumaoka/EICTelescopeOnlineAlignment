"""Apply an assumed tracker window response with independent source clocks."""
from __future__ import annotations

import argparse
from collections import Counter, deque
from dataclasses import dataclass, field
import heapq
import json
import math
from pathlib import Path
import xml.etree.ElementTree as ET

from geometry.mosaix import READOUT, decode as decode_mosaix
from geometry.mosaix.cellid import DESCRIPTOR, LAYERS, SYSTEM, TILES
from research_common import REPO, digest, done, write_json
from simulation.digitization import bit_fields, decode
from simulation.timeframe_export import (MOSAIX_OBSERVATION_COLUMNS, MOSAIX_OBSERVATION_SCHEMA,
                                         OBSERVATION_COLUMNS, append_observation, integer,
                                         validate_acquisition)
from simulation.timeframe_timing import REFERENCE_COMMIT, TimingCursor, TimingPlan


RESPONSE_SCHEMA = 'simulation-svt-window-response-v1'
MOSAIX_RESPONSE_SCHEMA = 'simulation-mosaix-window-response-v1'
DIGITIZED_SCHEMA = 'simulation-digitized-timeframes-v1'
EV_PER_GEV = 1_000_000_000
MAX_PS = 2**63 - 1
NOISELESS_EFFECTS = {'noise': False, 'background': False, 'dead_time': False}
WINDOW_COLUMNS = {'WindowSource': 'u32', 'WindowIndex': 'i64', 'WindowStartPs': 'i64',
                  'WindowEndPs': 'i64', 'WindowPartialFlags': 'u32'}
SIGNAL_COLUMNS = {'SignalWindow': 'u64', 'SignalCellID': 'u64', 'SignalSum': 'u64',
                  'SignalDisposition': 'u32', 'SignalObsSequence': 'u64'}
LINK_COLUMNS = {'ContributionSignal': 'u64', 'ContributionHit': 'u64'}
COLUMNS = OBSERVATION_COLUMNS | WINDOW_COLUMNS | SIGNAL_COLUMNS | LINK_COLUMNS
EMITTED, SUPPRESSED, PARTIAL = 1, 2, 3


@dataclass(frozen=True)
class Pixel:
    source: str
    cell_id: int
    x: int
    z: int
    tile: int | None = None


@dataclass(frozen=True)
class SiMAPSAdapter:
    hit_collection: str
    volume_mask: int
    sources: dict
    x_field: dict
    z_field: dict

    def pixel(self, cell_id):
        volume = cell_id & self.volume_mask
        if volume not in self.sources:
            raise ValueError(f'SiMAPS CellID {cell_id} refers to unmapped volume {volume}')
        return Pixel(self.sources[volume], cell_id, decode(cell_id, self.x_field), decode(cell_id, self.z_field))



@dataclass(frozen=True)
class MosaixAdapter:
    hit_collection = READOUT

    def pixel(self, cell_id):
        layer, tile, column, row = decode_mosaix(cell_id)
        return Pixel(f'layer{layer}', cell_id, column, row, tile)


def load_mosaix_adapter(geometry, config, sensor_ids):
    if (set(config) != {'schema', 'assumed_configuration', 'threshold_ev', 'effects'}
            or config['assumed_configuration'] is not True
            or config['effects'] != NOISELESS_EFFECTS
            or any(value is not False for value in config['effects'].values())
            or set(sensor_ids) != {f'layer{i}' for i in range(LAYERS)}):
        raise ValueError('Expected assumed MOSAIX response and six logical layer sources')
    integer(config['threshold_ev'], 'threshold_ev', 0, 2**64 - 1)
    root = ET.parse(geometry).getroot()
    detector = root.find("./detectors/detector[@name='Mosaix']")
    readout = root.find(f"./readouts/readout[@name='{READOUT}']")
    if (detector is None or detector.get('id') != str(SYSTEM) or detector.get('readout') != READOUT
            or detector.get('type') != 'DD4hep_SiTrackerBarrel' or readout is None
            or readout.findtext('id', '').strip() != DESCRIPTOR):
        raise ValueError('Expected the common MOSAIX compact and CellID descriptor')
    segmentation = readout.find('segmentation')
    layers = detector.findall('layer')
    # The installed downstream Plane 05 is material only. Never allocate a
    # timing source for it, or silently ignore an extra sensitive layer.
    passive = detector.find(f"layer[@id='{LAYERS}'][@module='FixtureRSUL{LAYERS}']")
    if passive is not None:
        module = detector.find(f"module[@name='FixtureRSUL{LAYERS}']")
        components = [] if module is None else module.findall('module_component')
        if len(components) != TILES or any(c.get('sensitive') != 'false' or
                                           c.get('material') != 'Silicon' for c in components):
            raise ValueError('Invalid passive MOSAIX plane')
        layers.remove(passive)
    if (segmentation is None or (segmentation.get('type'), segmentation.get('identifier_x'),
                                 segmentation.get('identifier_y')) != ('CartesianGridXY', 'column', 'row')
            or sorted(int(layer.get('id')) for layer in layers) != list(range(LAYERS))):
        raise ValueError('Expected six MOSAIX layers with column/row segmentation')
    modules = {module.get('name'): module for module in detector.findall('module')}
    for layer in layers:
        module = modules.get(layer.get('module'))
        if module is None or len(module.findall("module_component[@sensitive='true']")) != TILES:
            raise ValueError('Expected twelve sensitive tiles per MOSAIX layer')
    return MosaixAdapter()

def load_adapter(geometry, config, sensor_ids):
    """Map actual DD4hep SiMAPS volume/segmentation fields to assumed sources."""
    if isinstance(config, dict) and config.get('schema') == MOSAIX_RESPONSE_SCHEMA:
        return load_mosaix_adapter(geometry, config, sensor_ids)
    fields = {'schema', 'assumed_configuration', 'detector', 'threshold_ev', 'sources', 'effects'}
    if (not isinstance(config, dict) or set(config) != fields or config['schema'] != RESPONSE_SCHEMA
            or config['assumed_configuration'] is not True or config['effects'] != NOISELESS_EFFECTS
            or any(value is not False for value in config['effects'].values())):
        raise ValueError('Expected assumed SVT response; noise, background and dead time must be disabled')
    integer(config['threshold_ev'], 'threshold_ev', 0, 2**64 - 1)
    detector_name = config['detector']
    if detector_name != 'SiMAPS':
        raise ValueError('The initial response adapter supports the SVT SiMAPS detector')
    root = ET.parse(geometry).getroot()
    detector = root.find("./detectors/detector[@name='SiMAPS']")
    if detector is None or detector.get('type') != 'DD4hep_SiTrackerBarrel':
        raise ValueError('Expected the native barrel SiMAPS compact detector')
    readout_name = detector.get('readout')
    readout = next((node for node in root.findall('./readouts/readout')
                    if node.get('name') == readout_name), None)
    if readout is None:
        raise ValueError('Missing SiMAPS readout in compact XML')
    segmentation = readout.find('segmentation')
    if segmentation is None or segmentation.get('type') != 'CartesianGridXZ':
        raise ValueError('Expected native SiMAPS CartesianGridXZ readout')
    bit_layout = bit_fields(readout.findtext('id', '').strip())
    x_name = segmentation.get('identifier_x', 'x')
    z_name = segmentation.get('identifier_z', 'z')
    if (x_name == z_name or not {'system', 'layer', x_name, z_name} <= set(bit_layout)
            or x_name in ('system', 'layer') or z_name in ('system', 'layer')):
        raise ValueError('SiMAPS readout lacks distinct system, layer or segmentation ID fields')
    x_field, z_field = bit_layout[x_name], bit_layout[z_name]
    for bit_field in (x_field, z_field):
        if bit_field['width'] > (32 if bit_field['signed'] else 31):
            raise ValueError('Configured pixel coordinates do not fit in signed 32 bits')
    pixel_mask = sum(((1 << item['width']) - 1) << item['offset'] for item in (x_field, z_field))
    volume_mask = (2**64 - 1) ^ pixel_mask
    expected_layers = {int(layer.get('id')) for layer in detector.findall('layer')}
    actual_layers = set()
    sources = config['sources']
    by_volume = {}
    if not isinstance(sources, list) or len(sources) != len(sensor_ids):
        raise ValueError('Expected one response volume mapping for each timing sensor')
    for source in sources:
        if not isinstance(source, dict) or source.keys() != {'source_id', 'volume_id'}:
            raise ValueError('Each response source requires a source_id and DD4hep volume_id')
        source_id = source['source_id']
        volume = integer(source['volume_id'], 'volume_id', 1, 2**64 - 1)
        layer_id = decode(volume, bit_layout['layer'])
        if (not isinstance(source_id, str) or source_id in by_volume.values()
                or volume in by_volume or volume & volume_mask != volume or layer_id in actual_layers
                or decode(volume, bit_layout['system']) != int(detector.get('id'))):
            raise ValueError(f'Invalid or duplicate SiMAPS source/volume mapping {source!r}')
        actual_layers.add(layer_id)
        by_volume[volume] = source_id
    if actual_layers != expected_layers or set(by_volume.values()) != set(sensor_ids):
        raise ValueError('Response mapping must cover the compact SiMAPS layers and timing sensors')
    return SiMAPSAdapter(readout_name, volume_mask, by_volume, x_field, z_field)


@dataclass
class WindowSignal:
    pixel: Pixel
    contributions: list[tuple[int, float]] = field(default_factory=list)

    def received_signal(self):
        deposited = math.fsum(energy for _, energy in self.contributions) * EV_PER_GEV
        if not math.isfinite(deposited):
            raise ValueError('Summed window energy exceeds finite signal range')
        return integer(round(deposited), 'summed window signal', 0, 2**64 - 1)


@dataclass
class BufferedWindow:
    window: object
    owner: int
    signals: dict[int, WindowSignal] = field(default_factory=dict)


def _append_row(columns, schema, values):
    for column, value in zip(schema, values):
        columns[column].append(value)


class WindowResponse:
    """Buffer only pending physical windows and the TFs they can still modify."""

    def __init__(self, plan, adapter, duration_ps, width_ps, threshold_ev, merge_truth,
                 record_timing_truth):
        self.plan = plan
        self.timing = TimingCursor(plan, observe_resets=isinstance(adapter, MosaixAdapter))
        self.sources = validate_acquisition(plan.acquisition_config())
        self.slots = {source['source_id']: index for index, source in enumerate(self.sources)}
        self.adapter = adapter
        self.columns = COLUMNS | (MOSAIX_OBSERVATION_COLUMNS if isinstance(adapter, MosaixAdapter) else {})
        self.stop = integer(duration_ps, 'run_duration_ps', 1, MAX_PS)
        self.width = integer(width_ps, 'tf_duration_ps', 1, MAX_PS)
        if self.stop != plan.stop_ps:
            raise ValueError('Timing run extent differs from Composer input')
        self.threshold = integer(threshold_ev, 'threshold_ev', 0, 2**64 - 1)
        self.merge_truth = merge_truth
        self.record_timing_truth = record_timing_truth
        self.frames = {}
        self.release_queue = deque()
        self.close_queue = []
        self.windows = {}
        self.summary = Counter(dict.fromkeys((
            'contributing_hits', 'cross_tf_contributions', 'timing_records', 'partial_windows',
            'completed_signal_windows', 'partial_signals', 'suppressed_signals', 'pixel_data'), 0))
        self.partial_windows = {}
        for source in plan.sensor_ids:
            for time_ps in (0, self.stop - 1):
                window = plan.window_for(source, time_ps)
                if window.partial_at_start or window.partial_at_end:
                    owner = self.owner(window.start_ps)
                    self.partial_windows.setdefault(owner, set()).add(window)

    def owner(self, time_ps):
        # First-entry partial and the observed stop-time markers are explicit
        # endpoint cases. No hit exists at stop_ps because input is half-open.
        return min(max(0, time_ps), self.stop - 1) // self.width

    def buffer(self, window):
        key = (window.source_id, window.index)
        buffered = self.windows.get(key)
        if buffered is None:
            integer(window.index, 'physical window index', -2**63, MAX_PS)
            integer(window.start_ps, 'window start', -2**63, MAX_PS)
            integer(window.end_ps, 'window end', -2**63, MAX_PS)
            buffered = BufferedWindow(window, self.owner(window.start_ps))
            if buffered.owner not in self.frames:
                raise RuntimeError('Physical window owner was released before all contributions arrived')
            self.windows[key] = buffered
            heapq.heappush(self.close_queue, (min(window.end_ps, self.stop), *key))
        return buffered

    def ingest(self, frame):
        for collection, hits in frame['hits'].items():
            if collection != self.adapter.hit_collection and hits:
                self.summary[f'excluded_collection_{collection}'] += len(hits)
        source_hits = frame['hits'][self.adapter.hit_collection]
        start = frame['start_ps']
        end = start + frame['duration_ps']
        for index in range(len(source_hits)):
            hit = source_hits[index]
            time = integer(hit['truth_ps'], 'hit true ps', start, end - 1)
            if hit.get('duplicate') or hit['owner_tf'] != frame['id']:
                raise ValueError('Window response input must contain canonical Composer hits')
            energy = hit['energy_gev']
            if not math.isfinite(energy) or energy < 0:
                raise ValueError('Tracker hit energy must be finite and nonnegative')
            cell_id = integer(hit['cell_id'], 'hit CellID', 0, 2**64 - 1)
            pixel = self.adapter.pixel(cell_id)
            buffered = self.buffer(self.plan.window_for(pixel.source, time))
            signal = buffered.signals.get(cell_id)
            if signal is None:
                signal = buffered.signals[cell_id] = WindowSignal(pixel)
            target_frame = self.frames[buffered.owner]
            local_hit = self.merge_truth(target_frame, frame, self.adapter.hit_collection, index)
            signal.contributions.append((local_hit, energy))
            self.summary['contributing_hits'] += 1
            self.summary['cross_tf_contributions'] += buffered.owner != frame['id']

    def advance_timing(self, time_ps):
        for observation, truth in self.timing.advance_through(time_ps):
            target = self.frames[self.owner(truth['truth_time_ps'])]['columns']
            self.record_timing_truth(truth)
            if observation is not None:
                append_observation(target, self.sources, self.slots, observation, truth['truth_time_ps'])
                self.summary['timing_records'] += 1

    def close(self, buffered):
        window = buffered.window
        columns = self.frames[buffered.owner]['columns']
        window_index = len(columns['WindowSource'])
        flags = int(window.partial_at_start) | (2 * int(window.partial_at_end))
        _append_row(columns, WINDOW_COLUMNS, (self.slots[window.source_id], window.index,
                                             window.start_ps, window.end_ps, flags))
        self.summary['partial_windows' if flags else 'completed_signal_windows'] += 1
        for cell_id in sorted(buffered.signals):
            signal = buffered.signals[cell_id]
            integrated = signal.received_signal()
            sequence = 0
            if flags:
                disposition = PARTIAL
                self.summary['partial_signals'] += 1
            elif integrated < self.threshold:
                disposition = SUPPRESSED
                self.summary['suppressed_signals'] += 1
            else:
                disposition = EMITTED
                observation = self.timing.data_record(window)
                observation.update(pixel_x=signal.pixel.x, pixel_z=signal.pixel.z, signal=integrated)
                if signal.pixel.tile is not None:
                    observation['tile'] = signal.pixel.tile
                append_observation(columns, self.sources, self.slots, observation, window.end_ps)
                sequence = observation['sequence']
                self.summary['pixel_data'] += 1
            signal_index = len(columns['SignalWindow'])
            _append_row(columns, SIGNAL_COLUMNS, (window_index, cell_id, integrated, disposition, sequence))
            for hit_index, _ in signal.contributions:
                _append_row(columns, LINK_COLUMNS, (signal_index, hit_index))

    def advance(self, watermark):
        while self.close_queue and self.close_queue[0][0] <= watermark:
            when, source, index = heapq.heappop(self.close_queue)
            self.advance_timing(when)
            self.close(self.windows.pop((source, index)))
        self.advance_timing(watermark)
        while self.release_queue and self.release_queue[0][0] <= watermark:
            _, index = self.release_queue.popleft()
            yield self.frames.pop(index)

    def apply(self, source_frames):
        tf_count = (self.stop - 1) // self.width + 1
        seen = 0
        for index, frame in enumerate(source_frames):
            if index >= tf_count:
                raise ValueError('Composer contains an extra TF')
            start = index * self.width
            end = start + min(self.width, self.stop - start)
            if (frame['id'] != index or frame['start_ps'] != start
                    or frame['duration_ps'] != end - start or frame['columns']):
                raise ValueError('Inconsistent input TF extent, order or Composer column schema')
            if self.adapter.hit_collection not in frame['hits']:
                raise ValueError(f'Missing mapped collection {self.adapter.hit_collection}')
            frame['columns'] = {column: [] for column in self.columns}
            self.frames[index] = frame
            release = max(end, *(self.plan.window_for(sensor, end - 1).end_ps for sensor in self.plan.sensor_ids))
            self.release_queue.append((min(self.stop, release), index))
            for window in sorted(self.partial_windows.pop(index, ()), key=lambda item: (item.source_id, item.index)):
                self.buffer(window)
            self.ingest(frame)
            seen += 1
            yield from self.advance(self.stop if end == self.stop else end - 1)
        if seen != tf_count or self.frames or self.windows or self.partial_windows:
            raise ValueError('Incomplete input TFs or unreleased response state')


def run_response(input_path, geometry, config_path, timing_path, output):
    from simulation.timeframe_root import merge_truth, read_timeframes, write_timeframes

    input_sha = digest(input_path)
    geometry_sha = digest(geometry)
    metadata, frames = read_timeframes(input_path)
    stop = integer(metadata['run_duration_ps'], 'run_duration_ps', 1, MAX_PS)
    width = integer(metadata['tf_duration_ps'], 'tf_duration_ps', 1, MAX_PS)
    if (metadata.get('schema') != 'simulation-timeframe-v1'
            or integer(metadata['tf_count'], 'tf_count', 1, MAX_PS) != (stop - 1) // width + 1
            or metadata.get('columns') or metadata['geometry']['sha256'] != geometry_sha):
        raise ValueError('Input extent, columns or compact XML disagree with Composer metadata')
    config_bytes = config_path.read_bytes()
    timing_bytes = timing_path.read_bytes()
    config = json.loads(config_bytes)
    timing = TimingPlan(json.loads(timing_bytes), stop_ps=stop)
    adapter = load_adapter(geometry, config, timing.sensor_ids)
    if adapter.hit_collection not in metadata['hit_collections']:
        raise ValueError('Composer metadata lacks the mapped hit collection')

    output.mkdir(parents=True)
    for name, content in (('response_config.json', config_bytes), ('timing_config.json', timing_bytes)):
        with (output / name).open('xb') as stream:
            stream.write(content)
    write_json(output / 'acquisition.json', timing.acquisition_config())
    with (output / 'timing_truth.jsonl').open('x') as truth_stream:
        def record_truth(row):
            truth_stream.write(json.dumps(row, sort_keys=True) + '\n')

        response = WindowResponse(timing, adapter, stop, width, config['threshold_ev'], merge_truth, record_truth)
        records = {'schema': DIGITIZED_SCHEMA, 'columns': response.columns, 'response': {
            'assumed_configuration': True, 'hit_collection': adapter.hit_collection,
            'signal_unit': 'integer eV equivalent of deposited-energy sum',
            'rounding': 'round half to even after summing deposited energy',
            'threshold_ev': config['threshold_ev'], 'comparison': 'sum >= threshold after quantization',
            'effects': NOISELESS_EFFECTS, 'contribution_target': adapter.hit_collection,
            'data_sampling': 'timestamp and trigger count sampled at close after all timing observations; '
                             'local_sync_count is the finite counter of the closed window',
            'partial_flags': {'start': 1, 'end': 2},
            'disposition_codes': {'emitted': EMITTED, 'suppressed': SUPPRESSED, 'partial': PARTIAL},
            'response_configuration_sha256': digest(output / 'response_config.json'),
            'timing_configuration_sha256': digest(output / 'timing_config.json'),
            'timing_truth_path': 'timing_truth.jsonl',
            'reference_commit': REFERENCE_COMMIT,
            'implementation_sha256': {name: digest(REPO / name) for name in (
                'simulation/timeframe_response.py', 'simulation/timeframe_export.py',
                'simulation/timeframe_root.py', 'simulation/timeframe_timing.py',
                'simulation/_timing_reference/timing_model.py', 'simulation/digitization.py')}},
            'composer_input': {'path': str(input_path), 'sha256': input_sha}}
        if isinstance(adapter, MosaixAdapter):
            records['response'].update(profile=MOSAIX_OBSERVATION_SCHEMA,
                                       acquisition_sha256=digest(output / 'acquisition.json'))
        write_timeframes(output / 'digitized_timeframes.root', metadata | records, response.apply(frames))
    if digest(input_path) != input_sha or digest(geometry) != geometry_sha:
        raise RuntimeError('Composer ROOT or compact XML changed during response production')
    write_json(output / 'summary.json', dict(response.summary))
    done(output, passed=True, stage='digitized_timeframes')
    return dict(response.summary)


def main():
    default = Path(__file__).with_name('config')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', required=True, type=Path, help='Composer timeframe ROOT')
    parser.add_argument('--geometry', required=True, type=Path, help='Compact XML used by Composer')
    parser.add_argument('--config', type=Path, default=default / 'svt_timeframe_response.json')
    parser.add_argument('--timing', type=Path, default=default / 'timeframe_timing_assumed.json')
    parser.add_argument('--output-dir', required=True, type=Path)
    args = parser.parse_args()
    output = args.output_dir.resolve()
    if output == REPO / 'result' or not output.is_relative_to(REPO / 'result'):
        parser.error('--output-dir must be a fresh child of result/')
    try:
        summary = run_response(args.input.resolve(), args.geometry.resolve(), args.config.resolve(),
                               args.timing.resolve(), output)
    except (ValueError, OSError, KeyError, OverflowError, RuntimeError, ET.ParseError) as error:
        parser.exit(1, f'{error}\n')
    print(f'Assumed window response: {summary}')


if __name__ == '__main__':
    main()

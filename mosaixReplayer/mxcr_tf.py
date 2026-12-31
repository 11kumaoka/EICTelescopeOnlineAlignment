"""Build nominal-window TFs from independent mixed MXCR observations."""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter, deque
from dataclasses import dataclass, field
from heapq import heappop, heappush

from geometry.mosaix.cellid import LAYERS, MAX_LAYERS
from .mxcr import decode
from .mxcr_local_time import unwrap_candidates

MODULUS = 65536
SCHEMA = 'mosaix-parent-mxcr-v1'
LEGACY_LAYERS = tuple(range(LAYERS))


@dataclass(frozen=True)
class Policy:
    wait_ms: int = 4
    progress_windows: int = 2
    timeout_ms: int = 100
    counter_lag_windows: int = 64
    max_buffered: int = 100_000

    def __post_init__(self):
        for name, value in vars(self).items():
            if type(value) is not int or value < 0:
                raise ValueError(f'{name} must be a nonnegative integer')
        if (self.wait_ms > self.timeout_ms or not self.timeout_ms or not self.max_buffered
                or self.counter_lag_windows >= MODULUS or self.progress_windows >= MODULUS):
            raise ValueError('Invalid MXCR receipt or counter policy')


class WindowResolver:
    """Bracket wrapped observations with absolute Trigger/Heartbeat anchors."""

    def __init__(self, policy, report):
        self.policy = policy
        self.report = report
        self.anchor = None
        self.pending = []
        self.latest_trigger = None

    def push(self, record):
        if record.kind in (1, 4):
            if len(self.pending) >= self.policy.max_buffered:
                raise ValueError('Too many records awaiting an absolute Window anchor')
            self.pending.append((record, self.latest_trigger))
            return []
        anchor = record.local_absolute_window if record.kind == 2 else record.sync64_raw - 1
        if anchor < 0 or self.anchor is not None and anchor < self.anchor:
            self.report('anchor_regression', offset=record.offset, anchor=anchor, previous=self.anchor)
            return []
        lower = max(0, (self.anchor or 0) - self.policy.counter_lag_windows)
        resolved = []
        for queued, preceding in self.pending:
            value, candidates = unwrap_candidates(queued.window16, lower, anchor)
            if candidates != 1:
                self.report('window_unresolved', offset=queued.offset, window16=queued.window16,
                            candidates=candidates, lower=lower, upper=anchor)
            else:
                resolved.append((queued, value, preceding))
        self.pending.clear()
        self.anchor = anchor
        if record.kind == 2:
            self.latest_trigger = anchor
        return resolved

    def finish(self):
        for record, _ in self.pending:
            self.report('unbracketed_tail', offset=record.offset, window16=record.window16)
        self.pending.clear()


@dataclass
class _Window:
    packets: set = field(default_factory=set)
    observed: set = field(default_factory=set)
    empty: set = field(default_factory=set)
    hits: list = field(default_factory=list)
    late_hits: list = field(default_factory=list)
    duplicate: bool = False
    unconfigured_tile: bool = False


@dataclass
class _Layer:
    resolver: WindowResolver
    timing: tuple | None = None
    window_shift: int | None = None
    latest_id: int = -1
    excluded: int = 0
    # One example offset per Window16 since the last accepted anchor.
    prefix_windows: dict = field(default_factory=dict)
    prefix_at_anchor: int | None = None
    windows: dict = field(default_factory=dict)
    closed_ranges: list = field(default_factory=list)
    frontier: int = -1
    next_hit_id: int = 0
    prefix_issues: set = field(default_factory=set)
    receipt_issues: set = field(default_factory=set)
    enabled_tiles: frozenset = frozenset(range(12))
    gtas: tuple = tuple(range(12))
    previous_window16: dict = field(default_factory=dict)


def layer_ids(values):
    ids = tuple(values)
    if (not ids or any(type(i) is not int or not 0 <= i < MAX_LAYERS for i in ids)
            or ids != tuple(sorted(set(ids)))):
        raise ValueError(f'Expected distinct active layers in increasing order within 0..{MAX_LAYERS - 1}')
    return ids


class DirectTFBuilder:
    def __init__(self, policy, mappings, audit, run=0, *, active_layers=LEGACY_LAYERS,
                 skip_reversed_stf=False):
        if type(run) is not int or not 0 <= run < 2**32:
            raise ValueError('run must be uint32')
        self.active = layer_ids(active_layers)
        if len(mappings) != len(self.active) or any(sorted(row) != list(range(12)) or
                                    any(type(value) is not int for value in row) for row in mappings):
            raise ValueError('Expected a GTA-to-logical-tile permutation for each active layer')
        self.policy, self.audit, self.run = policy, audit, run
        self.layers = {i: _Layer(WindowResolver(policy, self._reporter(i)), gtas=tuple(mapping))
                       for i, mapping in zip(self.active, mappings)}
        self.markers = {}
        self.marker_issues = {}
        self.marker_ids = []
        self.boundaries = deque()
        self.previous = None
        self.count = 0
        self.buffered_packets = 0
        self.stats = Counter()
        self.skip_reversed_stf = skip_reversed_stf
        self.reversed_stfs = {}

    def _reversed(self, layer, record):
        # Match the existing MXCR audit: compare only like packet types
        # within the same GTA, in the original receipt order. Equal IDs
        # and the normal 65535 -> 0 wrap are not reversals.
        state = self.layers[layer]
        key = record.kind, record.tile_raw
        previous = state.previous_window16.get(key)
        state.previous_window16[key] = record.window16
        if previous is None or (record.window16 - previous) % MODULUS < MODULUS // 2:
            return False
        first = state.latest_id
        if first < 0:
            return False
        if first not in self.reversed_stfs and len(self.reversed_stfs) >= self.policy.max_buffered:
            raise ValueError('Too many reversed STF intervals awaiting synchronization')
        self.reversed_stfs.setdefault(first, set()).add(layer)
        self.report(layer, 'window_counter_regression_or_ambiguous_gap',
                    trigger_id=first, offset=record.offset, gta=record.tile_raw,
                    record_kind=record.kind, previous=previous, current=record.window16,
                    modular_delta=(record.window16 - previous) % MODULUS)
        # Do not let the offending record leak into an older TF even if
        # its Window16 would otherwise resolve to that earlier interval.
        return True

    def _reporter(self, layer):
        return lambda reason, **fields: self.report(layer, reason, **fields)

    def report(self, layer, reason, **fields):
        self.stats[reason] += 1
        if reason in {'anchor_regression', 'window_unresolved', 'trigger_id_regression',
                      'duplicate_trigger', 'invalid_input', 'unbracketed_tail'}:
            state = self.layers[layer]
            if state.latest_id < 0:
                state.prefix_issues.add(reason)
            else:
                fields['receipt_trigger_id'] = state.latest_id
                state.receipt_issues.add(reason)
        self.audit(dict(layer=layer, kind=reason, **fields))

    def header(self, layer, header):
        hz, cycles = header.clock_hz, header.sync_interval_cycles
        if hz is None or cycles is None or max(hz, cycles) >= 2**32:
            raise ValueError(f'Layer {layer}: missing or unrepresentable MXCR acquisition timing')
        state = self.layers[layer]
        state.timing = hz, cycles
        if header.configured_tiles is not None:
            state.enabled_tiles = frozenset(state.gtas[gta] for gta in header.configured_tiles)
            if not state.enabled_tiles:
                raise ValueError(f'Layer {layer}: no configured tiles')

    def _prefix_anchor(self, layer, record, previous):
        state = self.layers[layer]
        anchor = state.resolver.anchor
        if anchor != previous:
            state.prefix_at_anchor = None
        lower = max(0, (previous or 0) - self.policy.counter_lag_windows)
        for low, offset in state.prefix_windows.items():
            absolute, count = unwrap_candidates(low, lower, anchor)
            if count != 1:
                self.report(layer, 'prefix_window_unresolved', offset=offset, window16=low,
                            candidates=count, lower=lower, upper=anchor)
                state.prefix_issues.add('prefix_window_unresolved')
            if low == anchor % MODULUS:
                state.prefix_at_anchor = offset
        state.prefix_windows.clear()
        if record.kind == 2:
            self.audit(dict(kind='pre_trigger_data', layer=layer, count=state.excluded,
                            trigger_id=record.trigger_id, window=anchor))
            if state.prefix_at_anchor is not None:
                self.report(layer, 'start_window_before_trigger', offset=state.prefix_at_anchor,
                            window=anchor, trigger_id=record.trigger_id)
                state.prefix_issues.add('start_window_before_trigger')

    def observe(self, layer, record, now):
        state = self.layers[layer]
        self.stats[f'record_kind_{record.kind}'] += 1
        if record.kind == 1 and state.latest_id < 0:
            state.excluded += 1
            self.stats[f'pre_trigger_data_layer{layer}'] += 1
            state.prefix_windows.setdefault(record.window16, record.offset)
            return
        if record.kind in (3, 4):
            self.audit(dict(kind='heartbeat' if record.kind == 3 else 'readout_status',
                            layer=layer, offset=record.offset, raw=record.raw.hex()))
        if self.skip_reversed_stf and record.kind in (1, 4) and self._reversed(layer, record):
            if record.kind == 1:
                decode(record, verify_checksum=True, profile='plane0-20261217')
            return
        if record.kind == 2 and record.trigger_id <= state.latest_id:
            reason = 'duplicate_trigger' if record.trigger_id == state.latest_id else 'trigger_id_regression'
            self.report(layer, reason, trigger_id=record.trigger_id, offset=record.offset)
            return
        old_anchor = state.resolver.anchor
        for packet, window, preceding in state.resolver.push(record):
            if packet.kind == 1:
                self._packet(layer, packet, window, preceding)
            else:
                self.stats['resolved_readout_status'] += 1
        if record.kind not in (2, 3):
            return
        anchor = record.local_absolute_window if record.kind == 2 else record.sync64_raw - 1
        if anchor != state.resolver.anchor:
            return
        if state.latest_id < 0:
            self._prefix_anchor(layer, record, old_anchor)
        if record.kind != 2:
            return
        state.latest_id = record.trigger_id
        if record.trigger_id not in self.markers:
            if len(self.markers) >= self.policy.max_buffered:
                raise ValueError('Too many Trigger IDs awaiting layer synchronization')
            self.markers[record.trigger_id] = {}
            heappush(self.marker_ids, record.trigger_id)
        self.markers[record.trigger_id][layer] = record.local_absolute_window
        # Freeze diagnostics at the layer's closing Trigger, not at publication.
        # Several earlier TFs can still be waiting for another layer or grace.
        if state.receipt_issues:
            self.marker_issues.setdefault(record.trigger_id, {})[layer] = state.receipt_issues
            state.receipt_issues = set()
        self._synchronize(now)

    def _synchronize(self, now):
        limit = min(state.latest_id for state in self.layers.values())
        while self.marker_ids and self.marker_ids[0] <= limit:
            trigger_id = heappop(self.marker_ids)
            observations = self.markers.pop(trigger_id)
            issues = self.marker_issues.pop(trigger_id, {})
            self.audit(dict(kind='trigger', trigger_id=trigger_id, windows=observations))
            if len(observations) < len(self.active):
                self.stats['trigger_id_missing'] += 1
                self.audit(dict(kind='trigger_id_missing', trigger_id=trigger_id,
                                layers=sorted(set(self.active) - observations.keys())))
                continue
            windows = tuple(observations[i] for i in self.active)
            previous = self.previous
            self.previous = (trigger_id, windows)
            if previous is None:
                for state, start in zip(self.layers.values(), windows):
                    state.window_shift = start
                continue
            first, begins = previous
            if trigger_id != first + 1:
                self.stats['trigger_id_gap'] += 1
                self.audit(dict(kind='trigger_id_gap', trigger_ids=[first, trigger_id],
                                begin=begins, end=windows))
                continue
            if begins == windows:
                self.stats['unchanged_boundary'] += 1
                self.audit(dict(kind='unchanged_boundary', trigger_ids=[first, trigger_id], windows=windows))
                continue
            if len(self.boundaries) >= self.policy.max_buffered:
                raise ValueError('Too many TF intervals awaiting publication')
            self.boundaries.append((now, first, begins, windows, issues))

    def _packet(self, layer, packet, absolute, preceding):
        state = self.layers[layer]
        # Empty tile packets still count towards window coverage. Check their
        # wrapper here and leave malformed packets to the full decoder.
        if (len(packet.words) == 1 and packet.words[0] & 0xf000 == 0xe000
                and 0 <= packet.tile_raw < 12 and packet.tag_raw == 16 * packet.tile_raw
                and packet.words[0] & 255 == packet.window16 & 255):
            pixels = []
        else:
            pixels = decode(packet, verify_checksum=True, profile='plane0-20261217')['pixels']
        logical = state.gtas[packet.tile_raw]
        unconfigured = logical not in state.enabled_tiles
        if unconfigured:
            # Count each resolved DATA packet, even a duplicate or one received
            # after publication. Only its own Window can flag a published TF.
            self.report(layer, 'unconfigured_tile', window=absolute, offset=packet.offset,
                        gta=packet.tile_raw, logical_tile=logical, record_kind=packet.kind)
        late = preceding is not None and absolute < preceding
        if late:
            self.stats['data_older_than_preceding_trigger'] += 1
        if absolute < state.frontier:
            # The frontier includes skipped intervals. Distinguish them from
            # actually published ranges and from pre-sync data.
            i = bisect_right(state.closed_ranges, (absolute, float('inf'))) - 1
            published = i >= 0 and absolute < state.closed_ranges[i][1]
            reason = 'post_publication_data' if published else 'outside_tf_data'
            self.report(layer, reason, window=absolute, offset=packet.offset,
                        tile=packet.tile_raw, pixels=pixels)
            return
        window = state.windows.get(absolute)
        if window is None:
            window = state.windows[absolute] = _Window()
        if packet.raw in window.packets:
            window.duplicate = True
            self.report(layer, 'duplicate_data', window=absolute, offset=packet.offset)
            return
        if self.buffered_packets >= self.policy.max_buffered:
            raise ValueError('Too many DATA packets awaiting publication')
        window.packets.add(packet.raw)
        self.buffered_packets += 1
        if unconfigured:
            window.unconfigured_tile = True
        window.observed.add(logical)
        if not pixels:
            window.empty.add(logical)
        else:
            items = window.late_hits if late else window.hits
            for _, col, row in pixels:
                items.append(dict(source_id=f'layer{layer}', sequence=state.next_hit_id, tile=logical,
                                  pixel_x=col, pixel_z=row, signal=1, packet_offset=packet.offset))
                state.next_hit_id += 1

    def _pending(self, ends):
        pending = []
        for (i, layer), end in zip(self.layers.items(), ends):
            if layer.resolver.anchor < end + self.policy.progress_windows:
                pending.append(f'layer{i}')
                continue
            # A wrapped packet received since the latest anchor can still
            # belong below this boundary. Wait for the next absolute anchor.
            lower = max(0, layer.resolver.anchor - self.policy.counter_lag_windows)
            if any(record.kind == 1 and unwrap_candidates(record.window16, lower, end - 1)[1]
                   for record, _ in layer.resolver.pending):
                pending.append(f'layer{i}')
        return pending

    def ready(self, now, *, eos=False):
        while self.boundaries:
            closed_at, first, begins, ends, issues = self.boundaries[0]
            pending = self._pending(ends)
            elapsed = now - closed_at
            if not pending and elapsed >= self.policy.wait_ms * 1_000_000:
                reason = 'grace'
            elif eos:
                reason = 'eos'
            elif elapsed >= self.policy.timeout_ms * 1_000_000:
                reason = 'timeout'
            else:
                break
            self.boundaries.popleft()
            parent = self._frame(first, begins, ends, reason, pending, issues)
            if parent is not None:
                yield parent, closed_at

    def _frame(self, first, begins, ends, reason, pending, receipt_issues):
        reversed_layers = self.reversed_stfs.pop(first, set())
        dropped_hits = {}
        layers = {}
        any_hits, any_late, all_explicit = False, False, True
        for (i, state), begin, end in zip(self.layers.items(), begins, ends):
            name = f'layer{i}'
            hz, cycles = state.timing
            found = []
            issues = state.prefix_issues.union(receipt_issues.get(i, ()))
            state.prefix_issues.clear()
            if begin == end:
                issues.add('unchanged_boundary')
            for absolute in sorted(state.windows):
                if absolute >= end:
                    break
                window = state.windows.pop(absolute)
                self.buffered_packets -= len(window.packets)
                if absolute < begin:
                    self.report(i, 'pre_sync_window' if absolute < state.window_shift else 'skipped_window',
                                window=absolute, hits=window.hits + window.late_hits)
                    continue
                if reversed_layers:
                    dropped_hits[i] = dropped_hits.get(i, 0) + len(window.hits) + len(window.late_hits)
                    continue
                if window.duplicate:
                    issues.add('duplicate_data')
                if window.unconfigured_tile:
                    issues.add('unconfigured_tile')
                relative = absolute - state.window_shift
                found.append(dict(absolute_window=absolute, relative_window=relative,
                                  data_packets=len(window.packets),
                                  nominal_start_seconds=[relative * cycles, hz],
                                  observed_tiles=sorted(window.observed), explicit_empty_tiles=sorted(window.empty),
                                  hits=window.hits, late_hits=window.late_hits))
                all_explicit &= window.empty == state.enabled_tiles
                any_hits |= bool(window.hits or window.late_hits)
                any_late |= bool(window.late_hits)
            all_explicit &= len(found) == end - begin
            state.frontier = end
            if begin < end and not reversed_layers:
                if state.closed_ranges and state.closed_ranges[-1][1] == begin:
                    state.closed_ranges[-1] = (state.closed_ranges[-1][0], end)
                else:
                    state.closed_ranges.append((begin, end))
            layers[name] = dict(window_begin=begin, window_end=end, first_trigger_window=state.window_shift,
                                clock_hz=hz, sync_interval_cycles=cycles, calibration_offset_ps=0,
                                issues=sorted(issues), windows=found)
        if reversed_layers:
            self.stats['skipped_reversed_stf'] += 1
            self.audit(dict(kind='skipped_reversed_stf', trigger_ids=[first, first + 1],
                            reversed_layers=sorted(reversed_layers), dropped_layers=list(self.active),
                            dropped_hits={i: dropped_hits.get(i, 0) for i in self.active},
                            window_begins=begins, window_ends=ends))
            # Do not consume the dense transmitted frame index or EOS count.
            return None
        frame = dict(index=self.count, trigger_ids=[first, first + 1], layers=layers,
                     has_late_data=any_late, occupancy='nonempty' if any_hits else
                     'empty' if all_explicit and reason == 'grace' else 'unknown',
                     publication=dict(reason=reason, pending_layers=pending))
        if self.active != LEGACY_LAYERS:
            frame['active_layers'] = list(self.active)
        self.stats[f'publication_{reason}'] += 1
        self.count += 1
        return dict(schema=SCHEMA, time_basis='nominal_window', run=self.run, frame=frame)

    def finish_inputs(self):
        for i, state in self.layers.items():
            if state.latest_id < 0:
                self.audit(dict(kind='pre_trigger_data', layer=i, count=state.excluded,
                                trigger_id=None, window=None))
            state.resolver.finish()
        for trigger_id, windows in sorted(self.markers.items()):
            self.stats['trigger_id_missing'] += 1
            self.audit(dict(kind='trigger_id_missing', trigger_id=trigger_id,
                            windows=windows, layers=sorted(set(self.active) - windows.keys())))

    def finish(self):
        for first, layers in sorted(self.reversed_stfs.items()):
            self.audit(dict(kind='reversed_stf_without_emittable_interval', trigger_id=first,
                            reversed_layers=sorted(layers)))
        if self.previous is not None:
            trigger, windows = self.previous
            self.stats['unclosed_final_tf'] += 1
            self.audit(dict(kind='unclosed_final_tf', trigger_id=trigger, windows=windows))
        for i, state in self.layers.items():
            for window, data in sorted(state.windows.items()):
                reason = 'no_common_trigger' if state.window_shift is None else (
                    'pre_sync_window' if window < state.window_shift else 'unpublished_window')
                self.report(i, reason, window=window, hits=data.hits + data.late_hits)

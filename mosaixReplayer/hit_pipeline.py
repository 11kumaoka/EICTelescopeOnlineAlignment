"""Bounded MXCR receiver and fixed Window handoff for the direct MXTF path."""
from contextlib import ExitStack
from dataclasses import asdict
from queue import Empty, Full, Queue
from threading import Event, Thread
import time

from research_common import write_json
from .hit_buffer import HitSynchronizer
from .hit_tf import FixedTFBuilder
from .hit_time import CalibrationConfig
from .mxcr import MixedStreamDecoder, decode
from .mxtf import check_width
from .plane_map import check_chip


def incoming(bind, output, endpoints, idle_ms, poll):
    """Keep each PULL socket on its owning thread. Backpressure at 32 chunks."""
    messages = Queue(32)
    stop = Event()

    def put(item):
        while not stop.is_set():
            try:
                messages.put(item, timeout=.05)
                return
            except Full:
                continue

    def read():
        try:
            with ExitStack() as stack:
                sockets, poller = bind(stack)
                write_json(output / 'ready.json', dict(endpoints=endpoints))
                last = time.monotonic_ns()
                while sockets and not stop.is_set():
                    for socket, _ in poller.poll(20):
                        raw = socket.recv()
                        layer = sockets[socket]
                        if not raw:
                            poller.unregister(socket)
                            del sockets[socket]
                        put((time.monotonic_ns(), layer, raw))
                        last = time.monotonic_ns()
                    if time.monotonic_ns() - last >= idle_ms * 10**6:
                        raise ValueError('Missing stream end before idle timeout')
            put(None)
        except Exception as error:
            put(error)

    thread = Thread(target=read)
    thread.start()
    try:
        while True:
            try:
                item = messages.get(timeout=.02)
            except Empty:
                poll()
                continue
            if isinstance(item, Exception):
                raise item
            if item is None:
                break
            yield item
    finally:
        stop.set()
        thread.join()


def project(frame, mapping):
    hits, records = [], []
    # Match periodic MXTF ordering. Cross-socket arrival order must not
    # determine PODIO hit indices. Stable sort retains each plane's ordering,
    # including repeated pixels and corrected windows within this fixed TF.
    for row in sorted(frame.observations, key=lambda item: item.observation.layer):
        obs = row.observation
        r = obs.record
        relative = row.window - frame.begin
        if not 0 <= relative < 2**32 or row.window >= frame.end:
            raise ValueError('Invalid TF-relative Window')
        first = len(hits)
        if r.kind == 1:
            tile = mapping[obs.layer][r.tile_raw]
            for _, x, z in decode(r, profile='plane0-20261217', verify_checksum=True)['pixels']:
                hits.append([obs.layer, tile, x, z, relative])
        records.append(dict(layer=obs.layer, kind=r.kind, gta=r.tile_raw, offset=r.offset,
                            local=obs.window, corrected=row.window, late=obs.late,
                            first_hit=first, hits=len(hits)-first))
    wire = dict(timeframe_id=frame.tf_id, hits=hits)
    if len(mapping) != 6:
        wire['active_layer_mask'] = sum(1 << i for i in mapping)
    audit = dict(index=frame.tf_id, begin=frame.begin, end=frame.end,
                 calibration_id=frame.calibration_id, partial=frame.partial,
                 coverage=[dict(vars(c)) for c in frame.coverage], records=records)
    return dict(schema='mosaix-hit-tf-audit-v1', frame=audit), wire


class HitPipeline:
    def __init__(self, rows, width_ps, audit, options):
        self.rows = {r['layer']: r for r in rows}
        self.mapping = {i: r['gta_to_logical_tile'] for i, r in self.rows.items()}
        if any(sorted(m) != list(range(12)) or any(type(t) is not int for t in m)
               for m in self.mapping.values()):
            raise ValueError('Invalid GTA permutation')
        self.cfg = CalibrationConfig(layers=tuple(self.rows), window_ps=width_ps,
                                     phase_tolerance=.25, **options['calibration'])
        self.builder = FixedTFBuilder(self.cfg, {i: r['active_gta'] for i, r in self.rows.items()},
                                      suppressed={i: r['zero_suppression'] for i, r in self.rows.items()},
                                      tf_width_us=options['width'])
        self.options, self.audit = options, audit
        self.parser = {i: MixedStreamDecoder() for i in self.rows}
        self.headers = set()
        self.sync = None
        self.count = self.pixels = self.empty = 0
        self.first_rx = self.synced = None

    def header(self, i, header):
        check_chip(i, header, self.rows[i].get('expected_chip'))
        check_width(i, header.clock_hz, header.sync_interval_cycles, self.cfg.window_ps)
        if header.configured_tiles is not None and set(header.configured_tiles) != set(self.builder.tiles[i]):
            raise ValueError(f'Plane {i} GTA mismatch')
        mode = self.rows[i]['zero_suppression']
        acquisition = header.metadata['acquisition']
        for source in (header.metadata, acquisition):
            if source.get('zero_suppression', mode) is not mode:
                raise ValueError(f'Plane {i} suppression mismatch')
        self.headers.add(i)
        self.audit(dict(layer=i, active_gta=self.builder.tiles[i], zero_suppression=mode,
                        header_tiles=header.configured_tiles, header_mode=acquisition.get(
                            'zero_suppression', header.metadata.get('zero_suppression'))))

    def poll(self):
        if self.sync and self.sync.poll() in ('FAILED', 'RESYNCHRONIZING'):
            raise ValueError(f'Synchronization stopped: {self.sync.reason}')

    def release(self, batch, now, publish):
        self.poll()
        if not batch.accepted:
            raise ValueError('Rejected MXCR batch')
        if batch.progress is None:
            return
        if self.headers != set(self.rows):
            raise ValueError('Missing active layer header')
        if self.synced is None:
            self.synced = time.monotonic_ns()
        self.audit(dict(progress=asdict(batch.progress)))
        for frame in self.builder.consume(batch):
            parent, wire = project(frame, self.mapping)
            publish(parent, wire, now)
            self.count += 1
            self.pixels += len(wire['hits'])
            self.empty += not wire['hits']

    def feed(self, now, i, raw, publish):
        if self.sync is None:
            self.first_rx = now
            self.sync = HitSynchronizer(self.cfg, self.audit, **self.options['buffer'])
        stream = self.parser[i]
        if not raw:
            stream.finish()
            return
        for record in stream.feed(raw):
            if i not in self.headers:
                self.header(i, stream.header)
            if record.kind == 1 and record.tile_raw not in self.builder.tiles[i]:
                raise ValueError(f'Plane {i} inactive GTA {record.tile_raw}')
            batch = self.sync.feed(i, record)
            if batch.progress is not None or not batch.accepted or self.sync.state in ('FAILED', 'RESYNCHRONIZING'):
                self.release(batch, now, publish)

    def finish(self, now, publish):
        self.release(self.sync.finish(), now, publish)
        return dict(sync_mode='hit-correlation', synchronization_s=(self.synced-self.first_rx)/1e9,
                    synchronized_ns=self.synced, pixels=self.pixels, empty_frames=self.empty,
                    offsets=self.sync.job.result['offsets'], timing=self.sync.job.result['timing'])

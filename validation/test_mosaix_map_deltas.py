"""Live map filtering, chain integrity, and retention races without an HTTP server."""

from io import BytesIO
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from visualization.mosaix import map_deltas


class DeltaResponse(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.snapshots = self.root / 'snapshots'
        self.snapshots.mkdir()
        self.query = '/map-delta?base=100&after=101&end=103&maps='
        self.write(102)
        self.write(103)

    def path(self, n):
        return self.snapshots / f'live_{n:06d}.bins'

    def write(self, n, change=None):
        body = b''.join(struct.pack('<Id', idx, n * 3 + idx) for idx in [3, 4, 5])
        moments = [1, 0.25, -2.5, 2, 4, 5, 1]
        # Intentionally not in body order. The map with no changes has no payload.
        maps = {'hit_xy_l0':[24, 1, n+1000, moments], 'corr_x_w0_pair1_l3':[0, 2, n+800, moments],
                'corr_y_adj1_l2':[24, 0, 0, moments], 'corr_x_w2_ref5_l0':[36, 0, 0, moments]}
        header = dict(snapshot_id=n, map_base=100, run_id='run-93', maps=maps)
        if change:
            change(header)
        self.path(n).write_bytes(json.dumps(header).encode() + b'\n' + body)

    def response(self, names='all'):
        return map_deltas.delta_response(self.snapshots, self.query + names)

    def test_http_full_and_live_indexes_and_projection(self):
        import gzip
        from unittest.mock import Mock
        from visualization.mosaix.server import Handler

        def get(path):
            h = Handler.__new__(Handler)
            h.path, h.directory, h.wfile = path, self.snapshots, BytesIO()
            h.server = Mock(server_port=1234)
            h.headers = {'Host': '127.0.0.1:1234', 'Accept-Encoding': 'gzip'}
            h.send_response, h.send_header, h.end_headers, h.send_error = Mock(), Mock(), Mock(), Mock()
            h.do_GET()
            h.send_response.assert_called_once_with(200)
            h.send_error.assert_not_called()
            payload = h.wfile.getvalue()
            if ('Content-Encoding', 'gzip') in [c.args for c in h.send_header.call_args_list]:
                return gzip.decompress(payload)
            return payload

        (self.snapshots/'latest.json').write_bytes(b'{"snapshot_id":100}')
        self.assertEqual(json.loads(get('/latest.json?live=1'))['snapshot_id'], 100)
        (self.snapshots/'live.json').write_bytes(b'{"snapshot_id":103}')
        self.assertEqual(json.loads(get('/latest.json'))['snapshot_id'], 100)
        self.assertEqual(json.loads(get('/latest.json?live=1'))['snapshot_id'], 103)
        with patch('visualization.mosaix.server.monitor_state', return_value='alignment-running'):
            self.assertEqual(json.loads(get('/latest.json?live=1'))['snapshot_id'], 100)
        self.write(101)
        path = self.query.replace('after=101', 'after=100') + 'all'
        self.assertEqual(get(path), map_deltas.delta_response(self.snapshots, path))

    def test_subset_chain_offsets_and_exact_counts(self):
        stream = BytesIO(self.response('corr_y_adj1_l2%2Chit_xy_l0'))
        for n in (102, 103):
            header = json.loads(stream.readline())
            self.assertEqual(header['snapshot_id'], n)
            self.assertEqual(header['map_base'], 100)
            self.assertEqual(header['run_id'], 'run-93')
            maps = header['maps']
            self.assertEqual(list(maps), ['corr_y_adj1_l2', 'hit_xy_l0'])
            self.assertEqual(maps['corr_y_adj1_l2'][:3], [0, 0, 0])
            self.assertEqual(maps['hit_xy_l0'][:3], [0, 1, n+1000])
            self.assertEqual(maps['hit_xy_l0'][3][2], -2.5)
            self.assertEqual(struct.unpack('<Id', stream.read(12)), (5, n * 3 + 5))
        self.assertEqual(stream.read(), b'')

    def test_full_chain_and_aggregate_limit(self):
        stream = BytesIO(self.response())
        for n in (102, 103):
            maps = json.loads(stream.readline())['maps']
            self.assertEqual(len(maps), 4)
            body = stream.read(36)
            for name, indices in [('corr_x_w0_pair1_l3', [3, 4]), ('hit_xy_l0', [5])]:
                start, count, *_ = maps[name]
                self.assertEqual(list(struct.iter_unpack('<Id', body[start:start+12*count])),
                                 [(i, n * 3 + i) for i in indices])
        self.assertEqual(stream.read(), b'')
        with patch.object(map_deltas, '_MAX_RESPONSE', len(self.response()) - 1):
            with self.assertRaises(ValueError):
                self.response()
            self.assertTrue(self.response('hit_xy_l0'))

    def test_missing_or_replaced_delta_fails_entire_request(self):
        target = self.path(103)
        target.unlink()
        with self.assertRaises(FileNotFoundError):
            self.response()
        other = self.root / 'existing'
        self.write(103)
        target.rename(other)
        target.symlink_to(other)
        with self.assertRaises(ValueError):
            self.response()
        target.unlink()
        self.write(103)
        alias = self.root / 'alias'
        alias.symlink_to(self.snapshots, target_is_directory=True)
        with self.assertRaises(ValueError):
            map_deltas.delta_response(alias, self.query + 'all')

    def test_chain_identity_and_bounds_even_for_unselected_maps(self):
        for change in [
            lambda h: h.update(snapshot_id=104),
            lambda h: h.update(map_base=101),
            lambda h: h.update(run_id='another-run'),
            lambda h: h['maps'].pop('corr_y_adj1_l2'),
            lambda h: h['maps'].update({'../unsafe':[36, 0, 0, [0]*7]}),
            lambda h: h['maps'].update(corr_x_w0_pair1_l3=[0, True, 1, [0]*7]),
            lambda h: h['maps'].update(corr_x_w0_pair1_l3=[0, -2, 1, [0]*7]),
            lambda h: h['maps'].update(corr_x_w0_pair1_l3=[0, 3, 1, [0]*7]),
            lambda h: h['maps'].update(corr_x_w0_pair1_l3=[12, 2, 1, [0]*7]),
            lambda h: h['maps'].update(corr_x_w0_pair1_l3=[0, 2, 1, [0]*6]),
            lambda h: h['maps'].update(corr_x_w0_pair1_l3=[0, 2, 1, [float('nan')]*7]),
        ]:
            self.write(103, change)
            with self.assertRaises(ValueError):
                self.response('hit_xy_l0')
        self.write(103)
        self.path(103).write_bytes(self.path(103).read_bytes()[:-1])
        with self.assertRaises(ValueError):
            self.response()

    def test_bad_query_and_maximum_31_deltas(self):
        for suffix in ('', 'hit_xy_l6', 'all,hit_xy_l0', '../../x', 'corr_z_adj0_l1',
                       'hit_xy_l0,hit_xy_l0', 'hit_xy_l5', 'all&maps=hit_xy_l0'):
            with self.assertRaises(ValueError):
                self.response(suffix)
        for base, after, end in [(100,99,103), (0,101,103), (100,101,101), (100,101,132)]:
            with self.assertRaises(ValueError):
                map_deltas.delta_response(self.snapshots,
                    f'/map-delta?base={base}&after={after}&end={end}&maps=all')
        self.write(131)
        stream = map_deltas.delta_response(self.snapshots, '/map-delta?base=100&after=130&end=131&maps=all')
        self.assertEqual(json.loads(stream.split(b'\n',1)[0])['snapshot_id'], 131)

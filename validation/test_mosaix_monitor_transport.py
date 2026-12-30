"""Exercise conditional responses without opening a network listener."""
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from visualization.mosaix import server


class MonitorTransport(unittest.TestCase):
    def test_compact_set_feed_revalidates_and_rejects_corrupt_replacements(self):
        with tempfile.TemporaryDirectory() as d:
            run = Path(d)
            folder = run / 'set_alignment'
            folder.mkdir()
            progress = folder / 'progress.json'
            handler = server.Handler.__new__(server.Handler)
            handler.directory = run / 'snapshots'
            handler.runs = [run]
            handler.windows = None
            handler.server = Mock(server_port=1234)
            handler.headers = {'Host':'127.0.0.1:1234'}
            handler.path = '/set_alignment.json?compact=1'
            handler.send_response = Mock()
            handler.send_error = Mock()
            handler.end_headers = Mock()
            headers = {}
            handler.send_header = headers.__setitem__
            def request(status):
                handler.wfile = BytesIO()
                handler.send_response.reset_mock()
                handler.serve(True)
                handler.send_response.assert_called_once_with(status)
                handler.headers['If-None-Match'] = headers['ETag']
                return handler.wfile.getvalue()
            self.assertFalse(json.loads(request(200))['enabled'])
            self.assertEqual(request(304), b'')
            progress.write_text(json.dumps(dict(schema='mosaix-set-alignment-v1', run_id='a', sets=[])))
            self.assertTrue(json.loads(request(200))['enabled'])
            self.assertEqual(request(304), b'')
            progress.write_text('{')
            handler.serve(True)
            self.assertEqual(handler.send_error.call_args.args[0], 503)

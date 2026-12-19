import json
from pathlib import Path
import tempfile
import unittest

from visualization.mosaix.statistics_monitor import statistics_monitor


class StatisticsTest(unittest.TestCase):
    def test_sessions_and_incomplete_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            a, b, link = (directory / ('statistics-' + c*36 + '.jsonl') for c in 'abc')

            def line(run, t):
                return json.dumps(dict(run_id='same', run_number=run, elapsed=t, final=False)) + '\n'

            a.write_text(line(1, 1) + line(2, 2) + line(1, 3) + '{"run')
            b.write_text(line(1, 1))
            link.symlink_to(a)
            histories = statistics_monitor([directory, directory])
            self.assertEqual([[r['elapsed'] for r in h['samples']] for h in histories], [[1, 3], [2], [1]])

    def test_keep_latest_interval(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            path = directory / ('statistics-' + 'a'*36 + '.jsonl')
            path.write_text(''.join(json.dumps(dict(run_id='test', run_number=42, elapsed=t, final=False))
                                    + '\n' for t in range(1, 5001)))
            history, = statistics_monitor([directory])
            self.assertLess(len(history['samples']), 905)
            self.assertEqual([row['elapsed'] for row in history['samples'][-2:]], [4999, 5000])

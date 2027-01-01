"""Incremental monitor regression without ROOT or a running server."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from visualization.mosaix import set_monitor as alignment
from visualization.mosaix.statistics_monitor import statistics_monitor


def line(t, number=93, final=False):
    return json.dumps(dict(run_id='test', run_number=number, elapsed=t, final=final)) + '\n'


class StatisticsCursorTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / ('statistics-' + 'c'*36 + '.jsonl')

    def history(self):
        return [[row['elapsed'] for row in run['samples']] for run in statistics_monitor([self.root])]

    def test_no_rescan_of_old_lines_and_partial_tail(self):
        self.path.write_text(line(1) + line(2, 94) + line(3)[:20])
        self.assertEqual(self.history(), [[1], [2]])
        with patch('visualization.mosaix.statistics_monitor.json.loads', wraps=json.loads) as parse:
            self.assertEqual(self.history(), [[1], [2]])
            parse.assert_not_called()
            with self.path.open('a') as out:
                out.write(line(3)[20:] + line(4, 94, True))
            self.assertEqual(self.history(), [[1, 3], [2, 4]])
            self.assertEqual(parse.call_count, 2)
        with self.path.open('a') as out:
            out.write(line(5, 94))
        with self.assertRaises(ValueError):
            self.history()
        self.path.write_text(line(10))
        self.assertEqual(self.history(), [[10]])

    def test_rewrite_truncate_replace(self):
        self.path.write_text(line(1))
        self.assertEqual(self.history(), [[1]])
        self.path.write_text(line(2))
        self.assertEqual(self.history(), [[2]])
        self.path.write_text(line(4)+line(5))
        self.assertEqual(self.history(), [[4, 5]])
        self.path.write_text(line(3))
        self.assertEqual(self.history(), [[3]])
        incoming = self.root/'new'
        incoming.write_text(line(8))
        incoming.replace(self.path)
        self.assertEqual(self.history(), [[8]])

    def test_same_size_rewrite_with_identical_timestamps(self):
        self.path.write_text(line(1))
        self.assertEqual(self.history(), [[1]])
        # Rapid writes can share a timestamp on a container mount. Make the
        # collision deterministic even on filesystems with a finer clock.
        stamp = self.path.stat()
        self.path.write_text(line(2))
        self.assertEqual(self.path.stat().st_size, stamp.st_size)
        with patch('visualization.mosaix.statistics_monitor.os.fstat', return_value=stamp):
            self.assertEqual(self.history(), [[2]])
            with patch('visualization.mosaix.statistics_monitor.json.loads') as parse:
                self.assertEqual(self.history(), [[2]])
                parse.assert_not_called()

    def test_partial_line_completed_without_growth(self):
        self.path.write_text(line(1) + line(2)[:-1] + ' ')
        self.assertEqual(self.history(), [[1]])
        stamp = self.path.stat()
        self.path.write_text(line(1) + line(2))
        with patch('visualization.mosaix.statistics_monitor.os.fstat', return_value=stamp), \
                patch('visualization.mosaix.statistics_monitor.json.loads', wraps=json.loads) as parse:
            self.assertEqual(self.history(), [[1, 2]])
            self.assertEqual(parse.call_count, 1)

    def test_stride_and_last_rates_unchanged(self):
        first = 0
        for count in (1, 2, 30, 899, 900, 901, 1799, 1800, 2904, 7201):
            with self.path.open('a') as out:
                out.writelines(line(i) for i in range(first, count))
            first = count
            rows = list(range(count))
            self.assertEqual(self.history(), [rows[:-2:1+count//900] + rows[-2:]])


def stable(sid, n=1, initial='v0-start'):
    delta = [[.1, 0., 0., 0., 0., 0.]] * 6
    h = dict(count=n, sum=-150.*n, sum_squares=22500.*n, bins=[n]+[0]*401)
    return dict(set_id=sid, initial_id=initial, calibration_id='c'+str(sid), status='STABLE',
                history=[dict(iteration=0, status='update', delta=delta, proposal=delta),
                         dict(iteration=1, status='stable')], stable_residuals=dict(x=[h]*6, y=[h]*6))


class SetHistoryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root/'set_alignment').mkdir()

    def update(self, *items):
        doc = dict(schema=alignment.SCHEMA, run_id='test', run_number=93, sets=items)
        (self.root/'set_alignment/progress.json').write_text(json.dumps(doc))
        return alignment.set_monitor([self.root], compact=True)['runs'][0]

    def test_only_new_rows_processed_and_archive_preserved(self):
        a, b = stable(0), stable(1, 3, initial='c0')
        first = self.update(a)
        previous = deepcopy(first)
        with patch.object(alignment, '_proposals', wraps=alignment._proposals) as calculate, \
                patch.object(alignment, '_merge', wraps=alignment._merge) as merge:
            data = self.update(a, b)
            self.assertEqual(calculate.call_count, 1)
            self.assertEqual(merge.call_count, 1)
            self.assertEqual(data, self.update(b, a))
            self.assertEqual(calculate.call_count, 1)
            self.assertEqual(merge.call_count, 1)
        self.assertEqual(first, previous)
        summary = data['residual_summary']
        self.assertEqual(summary['ready'], 2)
        h = summary['histograms']['y'][5]
        self.assertEqual((h['bins'][0], h['count'], h['sum'], h['sum_squares']), (4, 4, -600., 90000.))
        legacy = alignment.set_monitor([self.root])['runs'][0]
        self.assertNotIn('residual_summary', legacy)
        self.assertEqual(legacy['sets'][0]['stable_residuals'], a['stable_residuals'])
        for row in legacy['sets']:
            del row['stable_residuals']
        self.assertEqual(data['sets'], legacy['sets'])

    def test_late_parent_and_correction(self):
        a, b = stable(0, 2), stable(1, 1, initial='c0')
        initial = self.update(dict(a, status='ITERATING'), b)
        self.assertNotIn('run_proposal', initial['sets'][1]['history'][0])
        self.assertEqual(initial['residual_summary']['ready'], 1)
        both = self.update(a, b)
        self.assertEqual(both['sets'][1]['history'][0]['run_proposal'][0][0], .2)
        self.assertEqual(both['residual_summary']['histograms']['x'][1]['count'], 3)
        a['history'][0]['delta'][0][0] = .5
        a['stable_residuals']['x'][0]['bins'][0] = True
        changed = self.update(a, b)
        self.assertEqual(changed['sets'][1]['history'][0]['run_proposal'][0][0], .6)
        self.assertEqual(changed['residual_summary']['ready'], 1)
        self.assertEqual(changed['residual_summary']['histograms']['x'][1]['count'], 1)
        self.assertNotIn('residual_summary', self.update(a))
        self.assertNotIn('residual_summary', self.update())


if __name__ == '__main__':
    unittest.main()

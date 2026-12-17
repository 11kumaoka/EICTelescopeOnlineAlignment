"""Failure cases for the offline-only MOSAIX correction reader."""
from pathlib import Path
import tempfile
import unittest

from calibration.alignment.mosaix import LABELS, correction, geometry, parse_result
from geometry.mosaix import load_config
from research_common import digest, write_json


class TestOfflineCorrection(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.job = Path(tmp.name)
        self.config = load_config()
        geometry(self.config).write_xml(self.job/'input.xml', acts_metadata=True)
        self.values = {k: (i-4)*.001 for i, k in enumerate(LABELS)}
        self.rows = [f'{k} {v} 1 {v} 0.0001 200\n' for k, v in self.values.items()]
        self.path = self.job/'millepede.res'
        self.path.write_text(' Parameter ! header\n'+''.join(reversed(self.rows)))
        (self.job/'mille.dat').write_bytes(b'test')
        (self.job/'millepede.log').write_text('No rank defect of the symmetric matrix')
        (self.job/'millepede.end').write_text('1 Ended with warnings (bad measurements)')
        write_json(self.job/'exit.json', dict(exit_code=0))
        binary = digest(self.job/'mille.dat')
        write_json(self.job/'command.json', dict(reconstruction_sha256=digest(self.job/'input.xml'),
                                                 mille_sha256=binary))
        self.fit = dict(rank=8, eigenvalues_per_mm2=[1.]*8, binary_sha256=binary,
                        parameters=[dict(label=k, pede_mm=v) for k, v in self.values.items()])

    def apply(self):
        return correction(self.config, self.job, self.fit, allow_offline_warning=True)

    def test_warning_requires_explicit_offline_use(self):
        with self.assertRaises(ValueError):
            correction(self.config, self.job, self.fit)
        updated, report = self.apply()
        self.assertEqual(self.config['updates'], [])
        self.assertEqual(report['correction_mm'], self.values)
        self.assertEqual(set(updated['updates'][0]), {'1', '2', '3', '4'})
        for label, (layer, axis) in LABELS.items():
            self.assertEqual(updated['updates'][0][str(layer)]['translation_mm']['XYZ'.index(axis)],
                             self.values[label])
        with self.assertRaises(ValueError):
            correction(updated, self.job, self.fit, allow_offline_warning=True)

    def test_invalid_rows(self):
        for bad in ('', self.rows[1], '800102 nan 1 0 1 20', '800102 inf 1 0 1 20',
                    '800102 1 1 0 0 20', '800502 1 1 0 1 20'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.path.write_text(''.join(self.rows[1:])+bad)
                parse_result(self.path)

    def test_rank_defect(self):
        self.fit['rank'] = 7
        with self.assertRaises(ValueError):
            self.apply()
        self.fit['rank'] = 8
        (self.job/'millepede.log').write_text('Rank defect')
        with self.assertRaises(ValueError):
            self.apply()

    def test_abnormal_status(self):
        (self.job/'millepede.end').write_text('2 error')
        with self.assertRaises(ValueError):
            self.apply()

    def test_tampered_result(self):
        self.path.write_text(self.path.read_text().replace('-0.004', '0.004'))
        with self.assertRaises(ValueError):
            self.apply()

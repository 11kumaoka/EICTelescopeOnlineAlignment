"""Check the saved generator input and independent Geant4 entry contract."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from research_common import digest
from simulation.beam_profile import KEK_PROFILE, generate_primaries
from simulation.generate_beam import (GENERATION_FILE, HEPMC_FILE, PROFILE_FILE, generate,
                                      load_generation)
from simulation.geant4 import simulate
from simulation.hepmc3_writer import read_beam_primaries


class SavedBeamTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.repo = Path(directory.name).resolve()
        self.output = self.repo / 'result' / 'generation'
        for module in ('simulation.generate_beam', 'simulation.geant4'):
            override = patch(f'{module}.REPO', self.repo)
            override.start()
            self.addCleanup(override.stop)

    def test_completed_generation_matches_saved_primary_events(self):
        generate(self.output, KEK_PROFILE, 8)
        profile, record, hashes = load_generation(self.output)
        self.assertEqual(record['events'], 8)
        self.assertEqual(record['event_reference'], {
            'plane_origin_mm': [249., 0., 0.], 'plane_normal': [1., 0., 0.], 'event_time_ns': 0.})
        self.assertEqual((self.output / PROFILE_FILE).read_bytes(), KEK_PROFILE.read_bytes())
        self.assertEqual(list(read_beam_primaries(self.output / HEPMC_FILE)),
                         list(generate_primaries(profile, 8)))
        for name, sha in hashes.items():
            self.assertEqual(digest(self.output / name), sha)
        with self.assertRaises(FileExistsError):
            generate(self.output, KEK_PROFILE, 8)

    def test_incomplete_and_tampered_generations_fail(self):
        generate(self.output, KEK_PROFILE, 2)
        path = self.output / HEPMC_FILE
        path.write_bytes(path.read_bytes() + b'\n')
        with self.assertRaisesRegex(ValueError, 'Changed generation input'):
            load_generation(self.output)
        (self.output / 'complete.json').unlink()
        with self.assertRaises(FileNotFoundError):
            load_generation(self.output)

    def test_geant4_rejects_a_mixed_mode_or_wrong_saved_count(self):
        generate(self.output, KEK_PROFILE, 2)
        options = {'beam': 'generated', 'generated_beam': self.output, 'events': None,
                   'seed': 1, 'geometry': self.repo / 'nominal.xml', 'build': self.repo / 'build',
                   'output_dir': self.repo / 'result' / 'transport'}
        for changed, message in [
            ({'events': 3}, 'match the saved generation event count'),
            ({'generated_beam': None}, 'requires --generated-beam'),
            ({'beam_profile': KEK_PROFILE}, 'requires --generated-beam'),
            ({'particle': 'e-'}, 'requires --generated-beam'),
            ({'beam': 'pencil'}, 'requires --beam generated'),
        ]:
            with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, message):
                simulate(SimpleNamespace(**(options | changed)))
        self.assertFalse(options['output_dir'].exists())

    def test_hepmc_reader_rejects_truncation_and_nonzero_vertex_time(self):
        generate(self.output, KEK_PROFILE, 1)
        path = self.output / HEPMC_FILE
        lines = path.read_text().splitlines(keepends=True)
        path.write_text(''.join(lines[:-1]))
        with self.assertRaisesRegex(ValueError, 'Missing HepMC3 beam footer'):
            list(read_beam_primaries(path))
        vertex, = (i for i, line in enumerate(lines) if line.startswith('V '))
        lines[vertex] = lines[vertex].removesuffix(' 0\n') + ' 1\n'
        path.write_text(''.join(lines))
        with self.assertRaisesRegex(ValueError, 'Invalid HepMC3 beam values'):
            list(read_beam_primaries(path))

    def test_manifest_consistency_is_checked_after_file_identity(self):
        generate(self.output, KEK_PROFILE, 1)
        path = self.output / GENERATION_FILE
        record = json.loads(path.read_text())
        record['event_reference']['event_time_ns'] = 2
        path.write_text(json.dumps(record))
        receipt_path = self.output / 'complete.json'
        receipt = json.loads(receipt_path.read_text())
        receipt['output_hashes'][path.name] = digest(path)
        receipt_path.write_text(json.dumps(receipt))
        with self.assertRaisesRegex(ValueError, 'event reference disagrees'):
            load_generation(self.output)


if __name__ == '__main__':
    unittest.main()

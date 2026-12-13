"""Check the HepMC3 text passed to the DDG4 external-input reader."""

from pathlib import Path
import tempfile
import unittest

from simulation.beam_profile import Primary
from simulation.hepmc3_writer import write_hepmc3


class HepMC3WriterTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'events.hepmc3'

    def test_one_transport_primary_and_explicit_vertex_per_event(self):
        samples = [
            Primary(pdg_id=11, mass_gev=0.00051099895,
                    position_mm=(249., 1.2345678901234567, -2.), momentum_gev=(2., 0.01, -0.03)),
            Primary(pdg_id=-13, mass_gev=0.1056583755,
                    position_mm=(0., 0., 0.), momentum_gev=(-0.01, -0.05, 3.)),
        ]
        write_hepmc3(self.path, iter(samples))
        lines = self.path.read_text(encoding='ascii').splitlines()
        self.assertEqual(lines[:2], ['HepMC::Version 3.00.00', 'HepMC::Asciiv3-START_EVENT_LISTING'])
        self.assertEqual(lines[-1], 'HepMC::Asciiv3-END_EVENT_LISTING')
        self.assertEqual(len(lines), 3 + 5 * len(samples))

        for index, sample in enumerate(samples):
            with self.subTest(event=index):
                event, units, incoming, vertex, outgoing = lines[2 + 5 * index:7 + 5 * index]
                self.assertEqual(event, f'E {index} 1 2')
                self.assertEqual(units, 'U GEV MM')

                vertex = vertex.split()
                self.assertEqual(vertex[:5], ['V', '-1', '0', '[1]', '@'])
                self.assertEqual(tuple(map(float, vertex[5:])), (*sample.position_mm, 0.))

                incoming, outgoing = incoming.split(), outgoing.split()
                self.assertEqual(incoming[:4], ['P', '1', '0', str(sample.pdg_id)])
                self.assertEqual(outgoing[:4], ['P', '2', '-1', str(sample.pdg_id)])
                self.assertEqual([incoming[-1], outgoing[-1]], ['4', '1'])
                self.assertEqual(incoming[4:-1], outgoing[4:-1])
                self.assertEqual(tuple(map(float, outgoing[4:-1])),
                                 (*sample.momentum_gev, sample.energy_gev, sample.mass_gev))

    def test_existing_input_is_immutable(self):
        self.path.write_text('existing input')
        with self.assertRaises(FileExistsError):
            write_hepmc3(self.path, ())
        self.assertEqual(self.path.read_text(), 'existing input')
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_failed_generation_leaves_no_partial_input(self):
        def interrupted_primaries():
            yield Primary(pdg_id=11, mass_gev=0.00051099895,
                          position_mm=(0., 0., 0.), momentum_gev=(2., 0., 0.))
            raise ValueError('interrupted generator')

        with self.assertRaisesRegex(ValueError, 'interrupted generator'):
            write_hepmc3(self.path, interrupted_primaries())
        self.assertEqual(list(self.path.parent.iterdir()), [])

    def test_nonfinite_primary_leaves_no_input(self):
        sample = Primary(pdg_id=11, mass_gev=0.00051099895,
                         position_mm=(249., float('nan'), 0.), momentum_gev=(2., 0., 0.))
        with self.assertRaisesRegex(ValueError, 'Non-finite HepMC3 primary in event 0'):
            write_hepmc3(self.path, [sample])
        self.assertEqual(list(self.path.parent.iterdir()), [])


if __name__ == '__main__':
    unittest.main()

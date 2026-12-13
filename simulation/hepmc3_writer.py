"""Stream beam primaries to HepMC3 Asciiv3 for the DDG4 HepMC3 reader."""

from math import hypot, isclose, isfinite
from os import link
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Iterable, Union

from simulation.beam_profile import Primary


_HEADER = 'HepMC::Version 3.00.00\nHepMC::Asciiv3-START_EVENT_LISTING\n'
_FOOTER = 'HepMC::Asciiv3-END_EVENT_LISTING\n'


def write_hepmc3(path: Union[str, Path], primaries: Iterable[Primary]) -> None:
    """Write one transported primary per event, with momentum in GeV and position in mm."""
    target = Path(path)
    stream = NamedTemporaryFile(mode='w', encoding='ascii', newline='\n', dir=target.parent,
                                prefix=f'.{target.name}.', delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(_HEADER)
            for event, primary in enumerate(primaries):
                x, y, z = primary.position_mm
                px, py, pz = primary.momentum_gev
                mass = primary.mass_gev
                energy = primary.energy_gev
                if not all(isfinite(value) for value in (x, y, z, px, py, pz, energy, mass)):
                    raise ValueError(f'Non-finite HepMC3 primary in event {event}')
                particle = f'{primary.pdg_id} {px:.17g} {py:.17g} {pz:.17g} {energy:.17g} {mass:.17g}'
                # DDG4 takes the transport vertex from the incoming particle's end
                # vertex. Status 4 supplies beam history and status 1 is transported.
                stream.write(f'E {event} 1 2\nU GEV MM\n'
                             f'P 1 0 {particle} 4\n'
                             f'V -1 0 [1] @ {x:.17g} {y:.17g} {z:.17g} 0\n'
                             f'P 2 -1 {particle} 1\n')
            stream.write(_FOOTER)
        link(temporary, target)
    finally:
        temporary.unlink()


def read_beam_primaries(path: Union[str, Path]) -> Iterable[Primary]:
    """Read the exact one-primary, zero-time HepMC3 records written above."""
    with Path(path).open(encoding='ascii') as stream:
        if stream.readline() + stream.readline() != _HEADER:
            raise ValueError('Invalid beam HepMC3 header')
        event = 0
        for event_header in stream:
            if event_header == _FOOTER and not stream.read(1):
                return
            units = stream.readline().strip()
            incoming = stream.readline().split()
            vertex = stream.readline().split()
            outgoing = stream.readline().split()
            if (event_header.split() != ['E', str(event), '1', '2'] or units != 'U GEV MM'
                    or len(incoming) != 10 or len(vertex) != 9 or len(outgoing) != 10
                    or incoming[:3] != ['P', '1', '0'] or incoming[-1] != '4'
                    or vertex[:5] != ['V', '-1', '0', '[1]', '@']
                    or outgoing[:3] != ['P', '2', '-1'] or outgoing[-1] != '1'
                    or incoming[3:-1] != outgoing[3:-1]):
                raise ValueError(f'Invalid HepMC3 beam records in event {event}')
            pdg = int(outgoing[3])
            px, py, pz, energy, mass = map(float, outgoing[4:9])
            x, y, z, time = map(float, vertex[5:9])
            momentum = (px, py, pz)
            position = (x, y, z)
            if (not all(map(isfinite, position + momentum + (energy, mass, time)))
                    or time != 0 or pdg == 0 or mass < 0 or hypot(*momentum) <= 0
                    or not isclose(energy, hypot(mass, *momentum), rel_tol=1e-15)):
                raise ValueError(f'Invalid HepMC3 beam values in event {event}')
            yield Primary(pdg, mass, position, momentum)
            event += 1
        raise ValueError('Missing HepMC3 beam footer')

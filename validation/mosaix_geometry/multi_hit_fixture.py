"""Make one validation event with both npsim shots and one duplicate CellID."""
import argparse
from pathlib import Path

from geometry.mosaix import READOUT, decode


def combine(simulation, output):
    import ROOT
    from podio import reading, root_io
    from podio.frame import Frame

    if output.exists():
        raise FileExistsError(output)
    readers = [reading.get_reader(str(simulation / shot / "events.edm4hep.root"))
               for shot in ("tile0", "tile11")]
    frames = [list(reader.get("events")) for reader in readers]
    if any(len(shot) != 1 for shot in frames):
        raise ValueError("Use one simulated event in each of the Tile 0 and Tile 11 shots")
    source = [frame[0].get(READOUT) for frame in frames]
    hits = ROOT.edm4hep.SimTrackerHitCollection()
    for collection, tile in zip(source, (0, 11)):
        addresses = [decode(int(hit.getCellID()))[:2] for hit in collection]
        if sorted(addresses) != [(layer, tile) for layer in range(6)]:
            raise ValueError(f"Expected one hit in Tile {tile} on each layer")
    particles = ROOT.edm4hep.MCParticleCollection()
    for index, collection in enumerate(source):
        particle = particles.create()
        particle.setPDG(11)
        particle.setGeneratorStatus(1)
        deposits = [(hit, hit.getTime()) for hit in collection]
        if index == 0:
            deposits.append((collection[0], collection[0].getTime() + 0.25))
        for original, time in deposits:
            hit = hits.create()
            hit.setCellID(original.getCellID())
            hit.setPosition(original.getPosition())
            hit.setEDep(original.getEDep())
            hit.setTime(time)
            # Use a valid local relation; the original MC truth is in the source file.
            hit.setParticle(particle)
    headers = ROOT.edm4hep.EventHeaderCollection()
    headers.push_back(frames[0][0].get("EventHeader")[0].clone())
    frame = Frame()
    frame.put(headers, "EventHeader")
    frame.put(particles, "MCParticles")
    frame.put(hits, READOUT)
    writer = root_io.Writer(str(output))
    writer.write_frame(frame, "events")
    writer._writer.finish()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("simulation", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    combine(args.simulation, args.output)

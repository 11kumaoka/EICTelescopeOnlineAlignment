"""Export generator-primary tracker cells for post-reconstruction matching only."""
import argparse
from pathlib import Path

from research_common import digest, write_json


def export(path, output):
    from podio import reading
    events = []
    for frame in reading.get_reader(str(path)).get('events'):
        primary, = [p for p in frame.get('MCParticles') if p.getGeneratorStatus() == 1]
        assert primary.getPDG() == 11
        cells = []
        for hit in frame.get('MosaixHits'):
            particle = hit.getParticle()
            if particle.isAvailable() and particle.getObjectID().index == primary.getObjectID().index:
                cells.append(int(hit.getCellID()))
        events.append(cells)
    write_json(output, dict(sha256=digest(path), events=events))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    export(args.input, args.output)

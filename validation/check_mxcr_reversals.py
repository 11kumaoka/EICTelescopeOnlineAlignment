"""Compare raw backward-transition candidates with independent clip annotations."""
import argparse
import csv
import io
from pathlib import Path
from zipfile import ZipFile

from validation.check_mxcr_local_time import scan


def verify(path):
    found = set()
    with ZipFile(path) as archive:
        sources = [name for name in archive.namelist() if name.endswith('.mxcr')]
        for name in sources:
            case, filename = name.split('/')
            layer = int(Path(filename).stem.removeprefix('plane'))

            def audit(row):
                if row['reason'] == 'backward_or_gap':
                    found.add((case, layer, row['offset'], row['gta'],
                               row['previous'], row['current']))

            with archive.open(name) as stream:
                scan(stream, layer, audit)
        # No labels, CSV records or Trigger information enter the resolver.
        with archive.open('anomaly_labels.csv') as labels:
            expected = {(r['case_id'], int(r['plane']), int(r['clip_offset']), int(r['gta']),
                         int(r['previous_window16']), int(r['current_window16']))
                        for r in csv.DictReader(io.TextIOWrapper(labels, encoding='utf-8'))}
    if not expected or found != expected:
        raise ValueError(('missing', expected-found, 'unexpected', found-expected))
    print(f'{len(sources)} excerpts, {len(found)} matched backward transitions')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    verify(parser.parse_args().archive)

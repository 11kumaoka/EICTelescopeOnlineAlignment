"""Read complete samples only. Each writer session and run number is independent."""

import json
import os
import re
import stat


def statistics_monitor(directories):
    runs = {}
    for directory in dict.fromkeys(directories):
        if directory.is_symlink() or not directory.is_dir():
            continue
        for path in sorted(directory.glob('statistics-*.jsonl')):
            if not re.fullmatch(r'statistics-[0-9a-fA-F-]{36}\.jsonl', path.name):
                continue
            if path.is_symlink() or not path.is_file():
                continue
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    continue
                for line in stream:
                    if not line.endswith(b'\n'):
                        break
                    row = json.loads(line)
                    key = (path.stem, row['run_id'], row['run_number'])
                    samples = runs.setdefault(key, [])
                    if samples and (samples[-1]['final'] or row['elapsed'] <= samples[-1]['elapsed']):
                        raise ValueError('Overlapping statistics sessions')
                    samples.append(row)
    # Bound chart size while retaining the latest interval for the rate display.
    return [dict(session=key[0], samples=rows[:-2:1 + len(rows)//900] + rows[-2:])
            for key, rows in runs.items()]

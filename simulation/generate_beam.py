"""Save geometry-independent beam events for a separate Geant4 transport run."""

import argparse
import hashlib
import json
from pathlib import Path
import platform

from research_common import REPO, digest, done, write_json
from simulation import beam_profile, hepmc3_writer


SCHEMA = 'beam-generation-v1'
PROFILE_FILE = 'beam_profile.json'
HEPMC_FILE = 'primaries.hepmc3'
GENERATION_FILE = 'generation.json'


def event_reference(profile):
    return {'plane_origin_mm': list(profile.origin_mm),
            'plane_normal': list(profile.forward_axis), 'event_time_ns': 0.0}


def save_beam_payload(directory, profile_bytes, profile, event_count):
    """Write the same two input files for standalone and combined operation."""
    config = directory / PROFILE_FILE
    with config.open('xb') as stream:
        stream.write(profile_bytes)
    hepmc3 = directory / HEPMC_FILE
    hepmc3_writer.write_hepmc3(hepmc3, beam_profile.generate_primaries(profile, event_count))
    return config, hepmc3


def generate(output_dir, config_path, event_count):
    output = Path(output_dir).resolve()
    config_path = Path(config_path).resolve()
    if not output.is_relative_to(REPO / 'result') or output == REPO / 'result':
        raise ValueError('Use a new child directory of result/')
    if type(event_count) is not int or event_count <= 0:
        raise ValueError('Positive event count required')
    config_bytes = config_path.read_bytes()
    profile = beam_profile.loads_beam_profile(config_bytes)
    output.mkdir(parents=True)
    config, hepmc3 = save_beam_payload(output, config_bytes, profile, event_count)
    write_json(output / GENERATION_FILE, {
        'schema': SCHEMA,
        'events': event_count,
        'config_source': str(config_path),
        'config_snapshot': {'path': config.name, 'sha256': digest(config)},
        'hepmc3': {'path': hepmc3.name, 'sha256': digest(hepmc3)},
        'event_reference': event_reference(profile),
        'software': {'python': platform.python_version(),
                     'sources': {path.name: digest(path) for path in
                         (Path(__file__), Path(beam_profile.__file__), Path(hepmc3_writer.__file__))}},
    })
    done(output, passed=True)


def load_generation(directory):
    """Open a completed generation and check hashes for the three fixed files."""
    directory = Path(directory).resolve()
    receipt = json.loads((directory / 'complete.json').read_text())
    if not isinstance(receipt, dict) or receipt.get('passed') is not True:
        raise ValueError('Generation needs a successful completion receipt')
    output_hashes = receipt.get('output_hashes')
    names = (PROFILE_FILE, HEPMC_FILE, GENERATION_FILE)
    if not isinstance(output_hashes, dict) or set(output_hashes) != set(names):
        raise ValueError('Generation completion receipt has the wrong files')
    config_bytes = (directory / PROFILE_FILE).read_bytes()
    manifest_bytes = (directory / GENERATION_FILE).read_bytes()
    observed_hashes = {PROFILE_FILE: hashlib.sha256(config_bytes).hexdigest(),
                       GENERATION_FILE: hashlib.sha256(manifest_bytes).hexdigest(),
                       HEPMC_FILE: digest(directory / HEPMC_FILE)}
    for name, sha in observed_hashes.items():
        if sha != output_hashes[name]:
            raise ValueError(f'Changed generation input: {directory / name}')
    record = json.loads(manifest_bytes)
    if (not isinstance(record, dict) or record.get('schema') != SCHEMA
            or type(record.get('events')) is not int or record['events'] <= 0):
        raise ValueError('Invalid generation schema or event count')
    for key, name in (('config_snapshot', PROFILE_FILE), ('hepmc3', HEPMC_FILE)):
        if record.get(key) != {'path': name, 'sha256': output_hashes[name]}:
            raise ValueError(f'Generation manifest disagrees with receipt for {name}')
    profile = beam_profile.loads_beam_profile(config_bytes)
    if record.get('event_reference') != event_reference(profile):
        raise ValueError('Generation event reference disagrees with its beam profile')
    return profile, record, output_hashes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--beam-profile', type=Path, required=True)
    parser.add_argument('--events', type=int, required=True)
    args = parser.parse_args()
    try:
        generate(args.output_dir, args.beam_profile, args.events)
    except (OSError, ValueError) as error:
        parser.exit(1, f'ERROR: {error}\n')


if __name__ == '__main__':
    main()

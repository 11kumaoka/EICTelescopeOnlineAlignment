"""Typed PODIO persistence and frame-local reconstruction of simulation Truth."""
import json


INT64_MIN, INT64_MAX = -(1 << 63), (1 << 63) - 1
INTEGER_TYPES = {'i64': ('int64_t', INT64_MIN, INT64_MAX),
                 'u64': ('uint64_t', 0, (1 << 64) - 1),
                 'u32': ('uint32_t', 0, (1 << 32) - 1),
                 'i32': ('int32_t', -(1 << 31), (1 << 31) - 1)}
IDENTITY = {'TruthTimePs': ('truth_ps', 'i64'), 'EventTimePs': ('relative_ps', 'i64'),
            'InjectionId': ('injection', 'u64'), 'SourceEntry': ('entry', 'u64'),
            'SourceIndex': ('index', 'u64'), 'OwnerTF': ('owner_tf', 'u64'),
            'IsCopy': ('duplicate', 'u32')}
ARRIVAL = {'ArrivalInjectionId': ('injection', 'u64'), 'ArrivalSourceEntry': ('entry', 'u64'),
           'ArrivalTruthTimePs': ('truth_ps', 'i64')}
MC_FIELDS = {'PDG': ('pdg', int), 'GeneratorStatus': ('generator_status', int),
             'SimulatorStatus': ('simulator_status', int), 'Charge': ('charge', float),
             'Mass': ('mass', float), 'Helicity': ('helicity', int)}
MC_VECTORS = {'Vertex': 'vertex', 'Endpoint': 'endpoint', 'Momentum': 'momentum',
              'MomentumAtEndpoint': 'momentum_at_endpoint'}
HIT_FIELDS = {'CellID': ('cell_id', int), 'EDep': ('energy_gev', float),
              'PathLength': ('path_length', float), 'Quality': ('quality', int)}
DETAIL_KEY = 'SimulationTimeframeMetadata'


def checked_integer(value, kind='i64'):
    _, lower, upper = INTEGER_TYPES[kind]
    if type(value) is not int or not lower <= value <= upper:
        raise ValueError(f'{kind} integer out of range: {value!r}')
    return value


def empty_frame(index, start, duration, collections):
    return {'id': index, 'start_ps': start, 'duration_ps': duration, 'arrivals': [],
            'particles': [], 'hits': {name: [] for name in collections}, 'columns': {}}


def _vector(value):
    return float(value.x), float(value.y), float(value.z)


def _index(value, collection):
    index = int(value.getObjectID().index)
    if not 0 <= index < len(collection) or value.getObjectID().collectionID != collection.getID():
        raise ValueError(f'Invalid frame-local PODIO relation index {index}')
    return index


def particle_rows(collection):
    rows = []
    for particle in collection:
        row = {key: convert(getattr(particle, 'get' + name)())
               for name, (key, convert) in MC_FIELDS.items()}
        row.update({key: _vector(getattr(particle, 'get' + name)()) for name, key in MC_VECTORS.items()})
        row.update(time_ns=float(particle.getTime()),
                   parents=[_index(parent, collection) for parent in particle.getParents()],
                   daughters=[_index(child, collection) for child in particle.getDaughters()])
        rows.append(row)
    return rows


def hit_rows(collection, particles):
    rows = []
    for hit in collection:
        particle = hit.getParticle()
        row = {key: convert(getattr(hit, 'get' + name)()) for name, (key, convert) in HIT_FIELDS.items()}
        row.update(time_ns=float(hit.getTime()), position=_vector(hit.getPosition()),
                   momentum=_vector(hit.getMomentum()),
                   mc=_index(particle, particles) if particle.isAvailable() else None)
        rows.append(row)
    return rows


def _identity(row):
    return row['injection'], row['entry'], row['index']


def merge_truth(target_frame, input_frame, collection, hit_idx):
    """Copy one hit and its MC family into the destination with fresh local indices."""
    source_hit = input_frame['hits'][collection][hit_idx]
    cache = target_frame.setdefault('_truth_index', {})
    if collection not in cache:
        cache[collection] = {_identity(row): idx
                             for idx, row in enumerate(target_frame['hits'][collection])}
    hit_lookup = cache[collection]
    identity = _identity(source_hit)
    if identity in hit_lookup:
        return hit_lookup[identity]

    source_particles = input_frame['particles']
    target_particles = target_frame['particles']
    if 'MCParticles' not in cache:
        cache['MCParticles'] = {_identity(row): idx for idx, row in enumerate(target_particles)}
    particle_lookup = cache['MCParticles']
    pending = [] if source_hit['mc'] is None else [source_hit['mc']]
    remap = {}
    additions = []
    while pending:
        index = pending.pop()
        if index in remap:
            continue
        old = source_particles[index]
        key = _identity(old)
        if key in particle_lookup:
            remap[index] = particle_lookup[key]
            continue
        remap[index] = particle_lookup[key] = len(target_particles)
        target_particles.append(dict(old, duplicate=old['owner_tf'] != target_frame['id']))
        additions.append(index)
        pending.extend(old['parents'])
        pending.extend(old['daughters'])
    for index in additions:
        old = source_particles[index]
        new = target_particles[remap[index]]
        for relation in ('parents', 'daughters'):
            new[relation] = [remap[item] for item in old[relation]]

    target_hits = target_frame['hits'][collection]
    hit_lookup[identity] = len(target_hits)
    target_hits.append(dict(source_hit, duplicate=source_hit['owner_tf'] != target_frame['id'],
                            mc=None if source_hit['mc'] is None else remap[source_hit['mc']]))
    return hit_lookup[identity]


def _put(frame, name, kind, values):
    import ROOT
    collection = ROOT.podio.UserDataCollection[INTEGER_TYPES[kind][0]]()
    for value in values:
        collection.push_back(checked_integer(value, kind))
    frame.put(collection, name)


def _read(frame, name, kind):
    import ROOT

    values = frame.get(name)
    if not isinstance(values, ROOT.podio.UserDataCollection[INTEGER_TYPES[kind][0]]):
        raise ValueError(f'{name} is not the declared {kind} collection')
    return [checked_integer(value, kind) for value in values]


def _parallel_write(frame, prefix, spec, rows):
    for suffix, (key, kind) in spec.items():
        _put(frame, prefix + suffix, kind,
             (int(row[key]) if key == 'duplicate' else row[key] for row in rows))


def _parallel_read(frame, prefix, spec, rows=None):
    data = {key: _read(frame, prefix + suffix, kind) for suffix, (key, kind) in spec.items()}
    if rows is None:
        rows = [{} for _ in next(iter(data.values()))]
    if any(len(values) != len(rows) for values in data.values()):
        raise ValueError(f'Inconsistent {prefix or "arrival"} parallel collection lengths')
    for key, values in data.items():
        for row, value in zip(rows, values):
            if key == 'duplicate' and value not in (0, 1):
                raise ValueError(f'Invalid {prefix} copy flag')
            row[key] = bool(value) if key == 'duplicate' else value
    return rows


def _write_frame(record, metadata):
    import ROOT
    from podio.frame import Frame

    frame = Frame()
    for name, key, kind in [('SimTFId', 'id', 'u64'), ('SimTFStartTimePs', 'start_ps', 'i64'),
                            ('SimTFDurationPs', 'duration_ps', 'i64')]:
        _put(frame, name, kind, [record[key]])
    start = record['start_ps']
    _parallel_write(frame, '', ARRIVAL, record['arrivals'])

    mc = ROOT.edm4hep.MCParticleCollection()
    particles = []
    for row in record['particles']:
        obj = mc.create()
        for name, (key, _) in MC_FIELDS.items():
            getattr(obj, 'set' + name)(row[key])
        for name, key in MC_VECTORS.items():
            getattr(obj, 'set' + name)(ROOT.edm4hep.Vector3d(*row[key]))
        obj.setTime(checked_integer(row['truth_ps'] - start) / 1000)
        particles.append(obj)
    for obj, row in zip(particles, record['particles']):
        for index in row['parents']:
            obj.addToParents(particles[index])
        for index in row['daughters']:
            obj.addToDaughters(particles[index])
    frame.put(mc, 'MCParticles')
    _parallel_write(frame, 'MCParticle', IDENTITY, record['particles'])

    for name in metadata['hit_collections']:
        rows = record['hits'][name]
        hits = ROOT.edm4hep.SimTrackerHitCollection()
        for row in rows:
            obj = hits.create()
            for field, (key, _) in HIT_FIELDS.items():
                getattr(obj, 'set' + field)(row[key])
            obj.setPosition(ROOT.edm4hep.Vector3d(*row['position']))
            obj.setMomentum(ROOT.edm4hep.Vector3f(*row['momentum']))
            obj.setTime(checked_integer(row['truth_ps'] - start) / 1000)
            if row['mc'] is not None:
                obj.setParticle(particles[row['mc']])
        frame.put(hits, name)
        _parallel_write(frame, name, IDENTITY, rows)

    declared = metadata.get('columns', {})
    if record['columns'].keys() - declared.keys():
        raise ValueError('Undeclared response columns')
    for name, kind in declared.items():
        _put(frame, name, kind, record['columns'].get(name, []))
    return frame


def _finish(writer):
    # The pinned Python interface exposes finish on the wrapped C++ writer.
    writer._writer.finish()


def write_timeframes(path, metadata, frames):
    import ROOT
    from podio import root_io
    from podio.frame import Frame

    with path.open('xb'):
        pass
    writer = root_io.Writer(str(path))
    meta = Frame()
    meta.put_parameter(DETAIL_KEY, json.dumps(metadata, sort_keys=True, allow_nan=False))
    writer.write_frame(meta, 'simulation_metadata')
    for record in frames:
        writer.write_frame(_write_frame(record, metadata), 'events')
    _finish(writer)


def read_timeframes(path):
    import ROOT
    from podio import reading

    reader = reading.get_reader(str(path))
    metadata = json.loads(reader.get('simulation_metadata')[0].get_parameter(DETAIL_KEY))

    def records():
        count = 0
        for frame in reader.get('events'):
            record = {}
            for name, key, kind in [('SimTFId', 'id', 'u64'), ('SimTFStartTimePs', 'start_ps', 'i64'),
                                    ('SimTFDurationPs', 'duration_ps', 'i64')]:
                values = _read(frame, name, kind)
                if len(values) != 1:
                    raise ValueError(f'{name} must contain exactly one value')
                record[key] = values[0]
            duration = metadata['tf_duration_ps']
            if (duration <= 0 or record['id'] != count or record['duration_ps'] != duration
                    or record['start_ps'] != checked_integer(count * duration)):
                raise ValueError('Inconsistent Timeframe extent or ID')
            count += 1
            mc_collection = frame.get('MCParticles')
            particles = particle_rows(mc_collection)
            record['particles'] = _parallel_read(frame, 'MCParticle', IDENTITY, particles)
            record['arrivals'] = _parallel_read(frame, '', ARRIVAL)
            record['hits'] = {name: _parallel_read(frame, name, IDENTITY,
                                                   hit_rows(frame.get(name), mc_collection))
                              for name in metadata['hit_collections']}
            for rows in record['hits'].values():
                for row in rows:
                    if (not 0 <= row['truth_ps'] < metadata['run_duration_ps']
                            or row['owner_tf'] != row['truth_ps'] // duration
                            or row['duplicate'] != (row['owner_tf'] != record['id'])):
                        raise ValueError('Inconsistent canonical or copied hit identity')
            record['columns'] = {name: _read(frame, name, kind)
                                 for name, kind in metadata.get('columns', {}).items()}
            yield record
        if count != metadata['tf_count'] or checked_integer(count * metadata['tf_duration_ps']) != metadata['run_duration_ps']:
            raise ValueError('ROOT Timeframe count differs from metadata')

    return metadata, records()


def read_columns(path, declared):
    """Read only explicitly named observation collections, independent of offline metadata."""
    import ROOT
    from podio import reading

    reader = reading.get_reader(str(path))
    for frame in reader.get('events'):
        yield {name: _read(frame, name, kind) for name, kind in declared.items()}

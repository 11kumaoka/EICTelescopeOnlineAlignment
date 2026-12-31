"""Apply a checked offline MOSAIX Pede result to the exact geometry it fitted."""
import copy
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

from calibration.alignment.pede import read_pede
from geometry.mosaix import Geometry, LAYERS, MAX_LAYERS, MIN_LAYERS
from research_common import digest

AXES = ('X', 'Y', 'Z', 'Rx', 'Ry', 'Rz')
MODES = {'yz': AXES[1:3], 'yzrx': AXES[1:4], 'full': AXES[1:], 'xyzrxyz': AXES,
         **{axis: (axis,) for axis in AXES[3:]}}


def layer_sets(identity):
    """Canonical order for model columns, sensor groups and reference orientation."""
    def checked(items):
        if (not isinstance(items, list) or not items
                or any(type(i) is not int or not 0 <= i < MAX_LAYERS for i in items)
                or len(set(items)) != len(items)):
            raise ValueError('Invalid MOSAIX layer list')
        return tuple(sorted(items))

    active = checked(identity.get('active_layers', list(range(LAYERS))))
    free = identity.get('fixed_layers') == [] and identity.get('mode') in ('yz', 'yzrx', 'xyzrxyz')
    ends = (active[0], active[-1])
    fixed = () if free else checked(identity.get('fixed_layers', list(ends)))
    targets = checked(identity.get('target_layers', [i for i in active if i not in fixed]))
    if free and targets != active:
        raise ValueError('All-layer alignment requires all active targets')
    if (len(active) < MIN_LAYERS or (not free and len(fixed) != 2) or set(fixed).intersection(targets)
            or not set(fixed + targets).issubset(active)):
        raise ValueError('Need two active reference layers disjoint from active targets')
    if type(identity.get('require_endpoints', False)) is not bool:
        raise ValueError('require_endpoints must be boolean')
    # The native file omits min_layers when every tracking layer is required.
    if 'min_layers' in identity and (type(identity['min_layers']) is not int
            or not MIN_LAYERS <= identity['min_layers'] < len(active)):
        raise ValueError('min_layers must be at least four and below the active layer count')
    if identity.get('require_endpoints') and ('min_layers' not in identity or fixed not in ((), ends)):
        raise ValueError('require_endpoints requires a partial track and both endpoints as references or no fixed layer')
    limit = identity.get('max_outliers', 0)
    if type(limit) is not int or limit not in (0, 1) or (limit and not identity.get('require_endpoints')):
        raise ValueError('max_outliers=1 requires both tracking endpoints')
    return fixed, targets


def settings(path):
    config = json.loads(path.read_text())
    if config == dict(schema='mosaix-layer-yz-v1', unit='mm', fixed_layers=[0,5],
                      labels=[[800002+100*i,800003+100*i] for i in range(1,5)]):
        return {}
    if (config.get('schema') != 'mosaix-layer-rigid-v1' or 'fixed_layers' not in config
            or config.get('mode') not in MODES or set(config)-{
                'schema','mode','fixed_layers','target_layers','active_layers','min_layers','require_endpoints','max_outliers'}):
        raise ValueError('Invalid MOSAIX configuration')
    fixed, targets = layer_sets(config)
    fields = {} if config['mode'] == 'yz' and fixed else dict(mode=config['mode'])
    if 'min_layers' in config:
        fields['min_layers'] = config['min_layers']
    if config.get('require_endpoints'):
        fields['require_endpoints'] = True
    if config.get('max_outliers'):
        fields['max_outliers'] = 1
    if 'active_layers' in config:
        fields['active_layers'] = sorted(config['active_layers'])
    if fixed != (0,5) or 'target_layers' in config or 'active_layers' in config:
        fields.update(fixed_layers=list(fixed), target_layers=list(targets))
    return fields


def model(identity):
    axes = MODES[identity.get('mode', 'yz')]
    return {800001 + 100*layer + AXES.index(axis): (layer, axis)
            for layer in layer_sets(identity)[1] for axis in axes}


def check_measurement_layers(event, block, mapping, identity=None):
    """Bind the recovery-mode journal to the physical layers in the sealed binary."""
    # Older six-layer journals did not carry the selection policy separately.
    if identity is None:
        identity = dict(min_layers=5, require_endpoints=True, max_outliers=1)
    active = sorted(identity.get('active_layers', range(LAYERS)))
    used, excluded = event.get('used_layers'), event.get('excluded_layers')
    if (not isinstance(used, list) or not isinstance(excluded, list)
            or any(type(i) is not int or i not in active for i in used + excluded)
            or len(used) < identity.get('min_layers', len(active)) or used != sorted(set(used))
            or (identity.get('require_endpoints') and (used[0], used[-1]) != (active[0], active[-1]))
            or len(excluded) > identity.get('max_outliers', 0)
            or set(used).intersection(excluded) or len(block) != 2*len(used)):
        raise ValueError('Invalid MOSAIX measurement or outlier layers')
    for value, sigma, local, columns in block:
        if (not all(math.isfinite(x) for x in (value, sigma, *local.values(), *columns.values()))
                or sigma <= 0 or any(k not in range(1, 5) for k in local)):
            raise ValueError('Invalid MOSAIX recovery equation')
    targets = {layer for layer, _ in mapping.values()}
    for i, layer in enumerate(used):
        keys = block[2*i][3].keys() | block[2*i+1][3].keys()
        expected = {layer} if layer in targets else set()
        if not keys <= mapping.keys() or {mapping[k][0] for k in keys} != expected:
            raise ValueError('Mille row pair differs from selected MOSAIX layer')


def fit_rank(identity):
    """Number of independent fit coordinates, excluding any gauge constraints."""
    n = len(model(identity))
    if not layer_sets(identity)[0]:
        n -= sum(1 if axis.startswith('R') else 2 for axis in MODES[identity['mode']])
    return n


LABELS = model({})


def unit(axis):
    return 'rad' if axis.startswith('R') else 'mm'


def estimates(labels, values, errors):
    return [dict(label=k, layer=l, axis=a, unit=unit(a), value=values[k], error=errors[k])
            for k, (l, a) in labels.items()]


def layer_moves(parameters):
    moves = {str(i): dict(translation_mm=[0.]*3, rotation_vector_rad=[0.]*3) for i in sorted({e["layer"] for e in parameters})}
    for e in parameters:
        axis = e['axis']
        key = 'rotation_vector_rad' if unit(axis) == 'rad' else 'translation_mm'
        moves[str(e['layer'])][key]['XYZ'.index(axis[-1].upper())] = e['value']
    return moves


def parse_result(path, labels=LABELS):
    """Reject duplicate or invalid rows before the shared reader collapses labels."""
    errors = {}
    for line in path.read_text().splitlines():
        fields = line.split()
        if not fields or fields[0] == 'Parameter':
            continue
        if len(fields) < 5 or not fields[0].isdigit():
            raise ValueError('Malformed MOSAIX Pede result')
        label = int(fields[0])
        if label in errors or label not in labels:
            raise ValueError('Duplicate or unknown alignment label')
        if not all(math.isfinite(float(value)) for value in fields[1:]) or float(fields[4]) <= 0:
            raise ValueError('Non-finite result or invalid Pede error')
        errors[label] = float(fields[4])
    values = read_pede(path)
    if values.keys() != labels.keys():
        raise ValueError('Missing MOSAIX alignment label')
    return values, errors


def geometry(config):
    n = len(config['updates'])
    pose = ('nominal', 'corrected', 'repeated')[n] if n < 3 else f'update_{n}'
    return Geometry(config, pose=pose)


def correction(config, job, fit, *, allow_offline_warning=False):
    """Return a new configuration. No truth input, scaling, publication or activation."""
    command = json.loads((job/'command.json').read_text())
    status = (job/'millepede.end').read_text().strip()
    code = status.split()[0] if status else ''
    allowed = ('0', '1') if allow_offline_warning else ('0',)
    if code not in allowed or json.loads((job/'exit.json').read_text())['exit_code'] != 0:
        raise ValueError(f'Unacceptable Pede exit: {status}')
    # This historical sidecar format stores translations only.
    identity = fit.get('identity', {})
    if identity.get('mode','yz') != 'yz' or command.get('identity', {}) != identity:
        raise ValueError('Wrong offline translation model')
    mapping = model(identity)
    if (fit['rank'] != len(mapping) or len(fit['eigenvalues_per_mm2']) != len(mapping)
            or not all(math.isfinite(x) and x > 0 for x in fit['eigenvalues_per_mm2'])
            or 'No rank defect of the symmetric matrix' not in (job/'millepede.log').read_text()):
        raise ValueError('Rank-deficient MOSAIX solution')
    if digest(job/'mille.dat') != command['mille_sha256'] or fit['binary_sha256'] != command['mille_sha256']:
        raise ValueError('Mille input mismatch')
    with TemporaryDirectory() as tmp:
        source = Path(tmp)/'input.xml'
        geometry(config).write_xml(source, acts_metadata=True)
        if digest(source) != command['reconstruction_sha256']:
            raise ValueError('Pede result belongs to another geometry')
    values, errors = parse_result(job/'millepede.res',mapping)
    if values != {p['label']: p['pede_mm'] for p in fit['parameters']}:
        raise ValueError('Pede result changed since validation')
    update = {}
    for label, (layer, axis) in mapping.items():
        change = update.setdefault(str(layer), dict(translation_mm=[0., 0., 0.],
                                                    rotation_vector_rad=[0., 0., 0.]))
        change['translation_mm']['XYZ'.index(axis)] = values[label]
    new = copy.deepcopy(config)
    new['updates'].append(update)
    geometry(new).compact(acts_metadata=True)  # Includes mechanical containment checks.
    return new, dict(status=status, rank=fit['rank'], correction_mm=values, errors_mm=errors,
                     source_sha256=command['reconstruction_sha256'], result_sha256=digest(job/'millepede.res'))

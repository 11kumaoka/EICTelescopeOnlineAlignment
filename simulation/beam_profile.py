"""Sample one primary per event in an independent beam coordinate system."""

from __future__ import annotations

from dataclasses import dataclass, field, fields
import json
import math
from pathlib import Path
import random


KEK_PROFILE = Path(__file__).with_name('config') / 'kek_pfar_dec2026.json'
SCHEMA = 'beam-profile-v1'

# PDG ID and rest mass in GeV for the standard beam-test particles.
_PARTICLES = {
    'e-': (11, 0.00051099895),
    'e+': (-11, 0.00051099895),
    'mu-': (13, 0.1056583755),
    'mu+': (-13, 0.1056583755),
    'pi+': (211, 0.13957039),
    'pi-': (-211, 0.13957039),
    'proton': (2212, 0.93827208816),
    'neutron': (2112, 0.93956542052),
    'gamma': (22, 0.0),
}
_PARTICLE_NAMES = {pdg: name for name, (pdg, _) in _PARTICLES.items()}
_PHASE_DIMENSIONS = 4
_PSD_TOLERANCE = 64 * math.ulp(1.0)
_MAX_DRAWS = 10_000


def _finite(value, name):
    if type(value) in (int, float):
        try:
            number = float(value)
            if math.isfinite(number):
                return number
        except OverflowError:
            pass
    raise ValueError(f'{name} must contain finite numbers')


def _vector(values, size, name):
    if not isinstance(values, (list, tuple)) or len(values) != size:
        raise ValueError(f'{name} must have {size} components')
    return tuple(_finite(value, name) for value in values)


def _unit(vector, name):
    scale = max(map(abs, vector))
    if scale == 0:
        raise ValueError(f'{name} must be nonzero')
    scaled = tuple(component / scale for component in vector)
    norm = math.hypot(*scaled)
    return tuple(component / norm for component in scaled)


def _cross(a, b):
    x, y, z = a
    u, v, w = b
    return (y * w - z * v, z * u - x * w, x * v - y * u)


def _correlation_factor(correlation, widths):
    """Factor the active correlation matrix before applying physical widths."""
    for i, row in enumerate(correlation):
        if row[i] != 1:
            raise ValueError('correlation must have a unit diagonal')
        for j, value in enumerate(row):
            if abs(value) > 1 or value != correlation[j][i]:
                raise ValueError('correlation must be symmetric with entries in [-1, 1]')
            if i != j and value != 0 and (widths[i] == 0 or widths[j] == 0):
                raise ValueError('Zero-width coordinates cannot have nonzero correlation')

    residual = [list(row) for row in correlation]
    for i, width in enumerate(widths):
        if width == 0:
            residual[i][i] = 0.0
    columns = []
    indices = range(_PHASE_DIMENSIONS)
    # Pivoting gives the remaining largest variance to each independent draw.
    # A zero residual is a valid singular covariance, including a point beam.
    for _ in indices:
        pivot = max(indices, key=lambda i: residual[i][i])
        variance = residual[pivot][pivot]
        if variance <= _PSD_TOLERANCE:
            if any(abs(value) > _PSD_TOLERANCE for row in residual for value in row):
                raise ValueError('correlation must be positive semidefinite')
            break
        root = math.sqrt(variance)
        column = tuple(residual[i][pivot] / root for i in indices)
        columns.append(column)
        for i in indices:
            for j in indices:
                residual[i][j] -= column[i] * column[j]
        for i in indices:
            residual[i][pivot] = residual[pivot][i] = 0.0
    return tuple(columns)


@dataclass(frozen=True)
class BeamProfile:
    """A Gaussian in (horizontal mm, vertical mm, horizontal mrad, vertical mrad).

    ``origin_mm`` anchors that transverse plane in global coordinates. ``forward``
    and ``horizontal`` are global direction vectors. The transverse horizontal
    axis is the projection of the horizontal hint onto the plane normal to forward.
    Angles are projected angles, so the two slopes are tan(angle_mrad / 1000).
    """

    particle: str
    pdg_id: int
    momentum_gev: float
    relative_momentum_spread: float
    center_mm: tuple[float, float]
    sigma_mm: tuple[float, float]
    mean_angle_mrad: tuple[float, float]
    sigma_angle_mrad: tuple[float, float]
    correlation: tuple[tuple[float, ...], ...]
    origin_mm: tuple[float, float, float]
    forward: tuple[float, float, float]
    horizontal: tuple[float, float, float]
    seed: int
    mass_gev: float | None = None
    forward_axis: tuple[float, float, float] = field(init=False)
    horizontal_axis: tuple[float, float, float] = field(init=False)
    vertical_axis: tuple[float, float, float] = field(init=False)
    _factor: tuple[tuple[float, ...], ...] = field(init=False, repr=False)
    _momentum_sigma_gev: float = field(init=False, repr=False)

    def __post_init__(self):
        if not isinstance(self.particle, str) or not self.particle.strip():
            raise ValueError('particle must be a nonempty name')
        if type(self.pdg_id) is not int or not 0 < abs(self.pdg_id) < 2**31:
            raise ValueError('pdg_id must be a nonzero signed 32-bit PDG ID')
        if type(self.seed) is not int or self.seed < 0:
            raise ValueError('seed must be a nonnegative integer')
        known = _PARTICLES.get(self.particle)
        if known is None:
            if self.pdg_id in _PARTICLE_NAMES:
                raise ValueError(f'pdg_id {self.pdg_id} requires particle {_PARTICLE_NAMES[self.pdg_id]}')
            mass = _finite(self.mass_gev, 'mass_gev for a custom particle')
        else:
            expected_pdg, mass = known
            if self.pdg_id != expected_pdg:
                raise ValueError(f'particle {self.particle} requires pdg_id {expected_pdg}')
            if self.mass_gev is not None and _finite(self.mass_gev, 'mass_gev') != mass:
                raise ValueError(f'mass_gev for particle {self.particle} must be {mass}')
        if mass < 0:
            raise ValueError('mass_gev must be nonnegative')
        object.__setattr__(self, 'mass_gev', mass)

        momentum = _finite(self.momentum_gev, 'momentum_gev')
        spread = _finite(self.relative_momentum_spread, 'relative_momentum_spread')
        momentum_sigma = momentum * spread
        if momentum <= 0 or spread < 0:
            raise ValueError('momentum_gev must be positive and relative_momentum_spread nonnegative')
        if not math.isfinite(momentum_sigma) or (spread > 0 and momentum_sigma == 0):
            raise ValueError('Absolute momentum spread is out of range')
        if not math.isfinite(math.hypot(momentum, mass)):
            raise ValueError('Nominal total energy is out of range')
        object.__setattr__(self, 'momentum_gev', momentum)
        object.__setattr__(self, 'relative_momentum_spread', spread)
        object.__setattr__(self, '_momentum_sigma_gev', momentum_sigma)

        for name in ('center_mm', 'sigma_mm', 'mean_angle_mrad', 'sigma_angle_mrad'):
            object.__setattr__(self, name, _vector(getattr(self, name), 2, name))
        widths = self.sigma_mm + self.sigma_angle_mrad
        if any(width < 0 for width in widths):
            raise ValueError('Phase-space widths must be nonnegative')
        if any(abs(angle / 1000) >= math.pi / 2 for angle in self.mean_angle_mrad):
            raise ValueError('Mean angles must point forward (absolute angle < pi/2)')

        matrix = self.correlation
        if not isinstance(matrix, (list, tuple)) or len(matrix) != _PHASE_DIMENSIONS:
            raise ValueError('correlation must be a 4 by 4 matrix')
        correlation = tuple(_vector(row, _PHASE_DIMENSIONS, 'correlation row') for row in matrix)
        object.__setattr__(self, 'correlation', correlation)
        object.__setattr__(self, '_factor', _correlation_factor(correlation, widths))

        for name in ('origin_mm', 'forward', 'horizontal'):
            object.__setattr__(self, name, _vector(getattr(self, name), 3, name))
        forward = _unit(self.forward, 'forward')
        horizontal_hint = _unit(self.horizontal, 'horizontal')
        vertical = _cross(forward, horizontal_hint)
        if math.hypot(*vertical) <= 1e-12:
            raise ValueError('horizontal must define a direction transverse to forward')
        vertical = _unit(vertical, 'vertical')
        object.__setattr__(self, 'forward_axis', forward)
        object.__setattr__(self, 'horizontal_axis', _unit(_cross(vertical, forward), 'horizontal axis'))
        object.__setattr__(self, 'vertical_axis', vertical)

    @classmethod
    def from_mapping(cls, config):
        if not isinstance(config, dict) or config.get('schema') != SCHEMA:
            raise ValueError(f'Beam profile schema must be {SCHEMA}')
        allowed = {item.name for item in fields(cls) if item.init}
        provided = set(config) - {'schema'}
        extra = provided - allowed
        missing = allowed - provided - {'mass_gev'}
        if extra or missing:
            raise ValueError(f'Invalid beam profile fields (missing {sorted(missing)}, unknown {sorted(extra)})')
        return cls(**{name: config[name] for name in provided})

    def to_mapping(self):
        return {'schema': SCHEMA, **{item.name: getattr(self, item.name)
                                    for item in fields(self) if item.init}}


def loads_beam_profile(data):
    """Read a JSON profile from the same bytes that can be saved for provenance."""
    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f'Duplicate beam profile key {key}')
            result[key] = value
        return result

    def invalid_constant(name):
        raise ValueError(f'Beam profile must contain finite numbers (got {name})')

    return BeamProfile.from_mapping(json.loads(data, object_pairs_hook=unique_keys,
                                               parse_constant=invalid_constant))


def load_beam_profile(path):
    return loads_beam_profile(Path(path).read_bytes())


@dataclass(frozen=True)
class Primary:
    pdg_id: int
    mass_gev: float
    position_mm: tuple[float, float, float]
    momentum_gev: tuple[float, float, float]

    @property
    def energy_gev(self):
        return math.hypot(self.mass_gev, *self.momentum_gev)


def _draw_phase_space(rng, profile):
    centers = profile.center_mm + profile.mean_angle_mrad
    widths = profile.sigma_mm + profile.sigma_angle_mrad
    for _ in range(_MAX_DRAWS):
        normals = [rng.gauss(0, 1) for _ in profile._factor]
        phase = tuple(center + width * math.fsum(column[i] * normal
                      for column, normal in zip(profile._factor, normals))
                      for i, (center, width) in enumerate(zip(centers, widths)))
        if not all(map(math.isfinite, phase)):
            raise ValueError('Sampled phase-space coordinates are out of range')
        x, y, x_mrad, y_mrad = phase
        angles = x_mrad / 1000, y_mrad / 1000
        if all(abs(angle) < math.pi / 2 for angle in angles):
            return x, y, *angles
    raise ValueError('Unable to sample a forward phase-space point')


def _draw_momentum(rng, profile):
    if profile._momentum_sigma_gev == 0:
        return profile.momentum_gev
    for _ in range(_MAX_DRAWS):
        momentum = rng.gauss(profile.momentum_gev, profile._momentum_sigma_gev)
        if not math.isfinite(momentum):
            raise ValueError('Sampled momentum is out of range')
        if momentum > 0:
            return momentum
    raise ValueError('Unable to sample a positive momentum')


def generate_primaries(profile, event_count):
    """Yield one primary per event with global positions and on-shell momenta."""
    if type(event_count) is not int or event_count < 0:
        raise ValueError('event_count must be a nonnegative integer')
    rng = random.Random(profile.seed)
    axes = tuple(zip(profile.forward_axis, profile.horizontal_axis, profile.vertical_axis))
    for _ in range(event_count):
        x, y, angle_x, angle_y = _draw_phase_space(rng, profile)
        position = tuple(origin + x * horizontal + y * vertical
                         for origin, (_, horizontal, vertical) in zip(profile.origin_mm, axes))
        slope_x, slope_y = math.tan(angle_x), math.tan(angle_y)
        norm = math.hypot(1, slope_x, slope_y)
        momentum = _draw_momentum(rng, profile)
        components = tuple(momentum * ((forward + slope_x * horizontal + slope_y * vertical) / norm)
                           for forward, horizontal, vertical in axes)
        primary = Primary(profile.pdg_id, profile.mass_gev, position, components)
        if not all(map(math.isfinite, position + components + (primary.energy_gev,))):
            raise ValueError('Sampled primary coordinates or energy are out of range')
        yield primary

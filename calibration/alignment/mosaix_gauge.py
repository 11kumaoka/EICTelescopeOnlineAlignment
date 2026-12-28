"""Reference frame for straight tracks in the MOSAIX telescope.

The straight-line fit cannot define the common pose of the telescope.
For parallel planes the longitudinal scale and transverse shears are
also degenerate. Define the frame by retaining the mean position,
linear position trends in beam X, and mean orientation of the input
geometry. For tilted planes this also restricts weak physical modes.
No plane is pinned. Absolute distances require external survey data.
"""
import numpy as np

from calibration.alignment.mosaix import MODES, fit_rank, layer_sets, model


def _blocks(identity, layer_x_mm):
    fixed, targets = layer_sets(identity)
    if fixed:
        return
    try:
        x = np.asarray([layer_x_mm[i] for i in targets], dtype=float)
    except (IndexError, KeyError, TypeError, ValueError) as error:
        raise ValueError("Missing MOSAIX layer centers in the active snapshot") from error
    if x.shape != (len(targets),) or not np.isfinite(x).all() or not np.all(np.diff(x) > 0):
        raise ValueError("MOSAIX layer centers must be ordered and finite")
    # Dimensionless slope coefficients, independent of origin and length unit.
    trends = np.column_stack((np.ones_like(x), (x - x.mean()) / np.ptp(x)))
    axes = MODES[identity['mode']]
    for index, axis in enumerate(axes):
        yield index, len(axes), trends[:, :1 if axis.startswith('R') else 2]


def basis(identity, layer_x_mm):
    """Orthonormal null basis for the constraints in model label order."""
    n = len(model(identity))
    if layer_sets(identity)[0]:
        return np.eye(n)
    # Separate QR by axis. Mixing mm and rad would make a normalized
    # information spectrum depend on the chosen length/angle units.
    out = np.zeros((n, fit_rank(identity)))
    first = 0
    for start, step, block in _blocks(identity, layer_x_mm):
        q = np.linalg.qr(block, mode='complete')[0][:, block.shape[1]:]
        last = first + q.shape[1]
        out[start::step, first:last] = q
        first = last
    return out


def steering(identity, layer_x_mm):
    """Exact Pede equalities. No artificial measurements or priors."""
    labels = list(model(identity))
    lines = []
    for start, step, block in _blocks(identity, layer_x_mm):
        for row in block.T:
            lines.append('Constraint 0.0')
            lines.extend(f'{key} {value:.17g}' for key, value in zip(labels[start::step], row) if value)
    return '\n'.join(lines)

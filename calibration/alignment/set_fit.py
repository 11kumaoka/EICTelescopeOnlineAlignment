"""One immutable MOSAIX time interval, one ACTS linearization, one proposed step.

All input tracks are local to the replay directory. The direct solve checks
Pede and supplies held-out predictions, never production alignment constants.
Each parent TF belongs to exactly one validation fold, even with many children.
"""
import json
import math
from pathlib import Path
import struct
from tempfile import TemporaryDirectory

import numpy as np

from calibration.alignment import mille, mosaix, mosaix_gauge, versioned_pede
from geometry.mosaix import LAYERS, MAX_LAYERS, MIN_LAYERS
from research_common import digest


STAGES = (("Y", "Z"), ("Y", "Z", "Rx"), ("X", "Y", "Z", "Rx"), mosaix.AXES)
# Keep the numeric stage IDs used by saved monitoring data.
FOUR_AXIS = 2
SIX_AXIS = 3
_DEFAULTS = dict(
    min_common=15, folds=5, min_significance=3.,
    max_condition_number=1.e8,
    max_increment=dict(X=7.5, Y=.5, Z=.5, Rx=.006, Ry=.006, Rz=.006),
    max_error=dict(X=.1, Y=.005, Z=.005, Rx=.003, Ry=.003, Rz=.003),
    max_plateau_bound=dict(X=.1, Y=.005, Z=.005, Rx=.003, Ry=.003, Rz=.003))


def validate_policy(policy=None):
    """Merge partial per-axis overrides, in mm and radians."""
    policy = {} if policy is None else policy
    if not isinstance(policy, dict) or policy.keys() - _DEFAULTS.keys():
        raise ValueError("Unknown set fit policy")
    result = {}
    for key, default in _DEFAULTS.items():
        value = policy.get(key, default)
        if isinstance(default, int):
            if type(value) is not int or value < 2:
                raise ValueError(key)
        else:
            if isinstance(default, dict):
                if not isinstance(value, dict) or value.keys() - default.keys():
                    raise ValueError(key)
                value = {**default, **value}
            numbers = value.values() if isinstance(default, dict) else (value,)
            if any(type(x) not in (int, float) or not 0 < x < math.inf for x in numbers):
                raise ValueError(key)
        result[key] = value
    if result["folds"] > min(50, result["min_common"]):
        raise ValueError("Too many validation folds")
    return result


def _journal(root):
    """Unversioned MosaixMille writes the order of v0.bin under its mutex."""
    selected, counts = [], {}
    run = None
    with (root/"mille/events.jsonl").open() as stream:
        for line in stream:
            row = json.loads(line)
            tf, event = row["tf"], row["event"]
            if run is None:
                run = row["run"]
            if (row["run"] != run or row["version"] != 0 or (tf, event) in counts
                    or any(type(i) is not int or i < 0 for i in (tf, event))):
                raise ValueError("Mixed or duplicate set input")
            counts[tf, event] = len(row["tracks"])
            for idx, entry in enumerate(row["tracks"]):
                if entry["record"] != len(selected) or entry["track"] != idx:
                    raise ValueError("Wrong set-local Mille record order")
                selected.append((tf, entry))

    sumsq = n = 0
    with (root/"tracks.jsonl").open() as stream:
        for line in stream:
            row = json.loads(line)
            tracks = row["alignmentTracks"]
            if counts.pop((row["tfID"], row["eventID"]), None) != len(tracks):
                raise ValueError("Mismatch between track and Mille journals")
            for track in tracks:
                for state in track.get("states", []):
                    for residual in state["residualMM"]:
                        if not math.isfinite(residual):
                            raise ValueError("Non-finite local residual")
                        sumsq += residual**2
                        n += 1
    if counts or not math.isfinite(sumsq):
        raise ValueError("Incomplete or invalid set tracking journal")
    return selected, math.sqrt(sumsq/n) if n else None


def _sample(root, identity, mapping):
    selected, rms = _journal(root)
    path = root/"mille/v0.bin"
    if not selected and not path.exists():
        return [], rms
    rows = []
    for (tf, event), block in zip(selected, mille.records(path), strict=True):
        versioned_pede._check_rigid_rows(block, identity, mapping)
        if identity.get("max_outliers"):
            mosaix.check_measurement_layers(event, block, mapping, identity)
        if any(not all(math.isfinite(v) for v in (value, sigma, *local.values(), *cols.values()))
               or sigma <= 0 or not local.keys() <= {1, 2, 3, 4}
               for value, sigma, local, cols in block):
            raise ValueError("Invalid set equation")
        normal, rhs, cost = mille.profile(block, list(mapping), require_global_rank=False)
        if not (np.isfinite(normal).all() and np.isfinite(rhs).all()
                and math.isfinite(cost) and cost >= -1.e-7):
            raise ValueError("Non-finite or invalid profiled Mille equation")
        rows.append((tf, block, normal, rhs, max(cost, 0.), event.get("cholesky_mm")))
    return rows, rms


def _model(identity, x, mapping, stage):
    """Restrict the exact same all-layer gauge to the chosen axes."""
    keys = [i for i, (_, axis) in enumerate(mapping.values()) if axis in STAGES[stage]]
    labels = [list(mapping)[i] for i in keys]
    q = mosaix_gauge.basis(identity, x)[keys]
    q = q[:, np.any(q != 0, axis=0)]
    # Each constraint is specific to one axis. Fixed references need no extra gauge.
    equations = mosaix_gauge.steering(identity, x).split("Constraint 0.0\n")[1:]
    constraints = "".join("Constraint 0.0\n" + row for row in equations if int(row.split()[0]) in labels)
    if constraints.count("Constraint") != len(keys) - q.shape[1]:
        raise ValueError("Unexpected set alignment gauge")
    return keys, labels, q, constraints


def _write_stage(path, rows, labels, sigma_scale):
    """Double-precision Mille records, omitting the inactive global columns."""
    with path.open("xb") as stream:
        for _, block, *_ in rows:
            data = [(0., 0)]
            for value, sigma, local, glob in block:
                data.append((value, 0))
                data.extend((v, k) for k, v in local.items())
                data.append((sigma * sigma_scale, 0))
                data.extend((v, k) for k, v in glob.items() if k in labels)
            values, indices = zip(*data)
            n = len(data)
            stream.write(struct.pack(f"<i{n}d{n}i", -2*n, *values, *indices))


def _pede(rows, labels, constraints, expected, errors, rank, build, timeout, sigma_scale):
    # Isolate each solver in the system temp directory. Short-lived Pede
    # files on a bind mount can reappear after the solver removes them.
    with TemporaryDirectory(prefix="mosaix-pede-") as folder:
        job = Path(folder)
        binary = job/"stage.bin"
        _write_stage(binary, rows, labels, sigma_scale)
        sha = digest(binary)
        values, status, _ = versioned_pede.run_pede(
            binary, sha, job, labels, build, timeout, {"kind": "set-local"},
            constraints=constraints, presigma=0.)
        checked, reported = mosaix.parse_result(job/"millepede.res", {k: None for k in labels})
        log = (job/"millepede.log").read_text()
        if constraints:
            versioned_pede._check_multiplier_log(log, len(labels), rank)
        if ("No rank defect of the symmetric matrix" not in log
                or values != checked or digest(binary) != sha
                or not np.allclose([reported[k]/sigma_scale for k in labels], errors, rtol=1.e-4, atol=0.)
                or not np.allclose([values[k] for k in labels], expected, rtol=1.e-4, atol=2.e-8)):
            raise ValueError("Pede failed independent set verification")
        return np.array([values[k] for k in labels]), status


class _Weak(ValueError):
    """A mathematically underdetermined or poorly observed stage."""


def _solve(matrix, rhs, q, limit):
    reduced = q.T @ ((matrix + matrix.T) * .5) @ q
    if np.linalg.matrix_rank(reduced) < q.shape[1]:
        raise _Weak("Rank deficient")
    try:
        np.linalg.cholesky(reduced)
        cond = versioned_pede.normalized_spectrum(reduced)["condition_number"]
        if not math.isfinite(cond) or cond > limit:
            raise _Weak("Ill-conditioned")
        solution = q @ np.linalg.solve(reduced, q.T @ rhs)
        if not np.isfinite(solution).all():
            raise ValueError("Nonfinite constrained solution")
        return solution, reduced, cond
    except (ValueError, np.linalg.LinAlgError) as exc:
        raise _Weak(str(exc)) from exc


def _scale(values, bounds):
    # One scale per step preserves the zero-mean and zero-trend constraints.
    return 1. / max(1., float(np.max(np.abs(values)/bounds)))


def _spatial_model(block, labels, cholesky_mm):
    """Undo the native per-hit whitening, then profile in physical mm."""
    # MosaixMille writes L^-1 times both residual and derivatives, with
    # unit binary sigma. L is the lower triangle of the 2D covariance factor.
    factors = np.asarray(cholesky_mm, dtype=float)
    if (factors.shape != (len(block)//2, 3) or not np.isfinite(factors).all()
            or np.any(factors[:, (0, 2)] <= 0) or any(row[1] != 1. for row in block)):
        raise ValueError("Invalid or missing MOSAIX measurement factors. Rebuild MosaixMille.")
    model = np.array([[*(row[2].get(k, 0.) for k in range(1, 5)), row[0],
                       *(row[3].get(k, 0.) for k in labels)] for row in block])
    a, b, c = factors.T
    model[1::2] = b[:, None]*model[::2] + c[:, None]*model[1::2]
    model[::2] *= a[:, None]
    basis, _ = np.linalg.qr(model[:, :4])
    design = model[:, 4:]
    projected = design - basis @ (basis.T @ design)
    rms = float(np.sqrt(np.mean(projected[:, 0]**2)))
    resolution = float(np.sqrt(np.sum(factors**2) / len(block)))
    return projected, rms, resolution


def _weighted_rows(rows, spatial, *, for_pede=False):
    """Huber weights in mm. Retain every track, with a floor at sensor resolution."""
    threshold = max(float(np.median([s[1] for s in spatial])),
                    float(np.median([s[2] for s in spatial])))
    for row, (_, rms, _) in zip(rows, spatial, strict=True):
        if rms <= threshold:
            yield row[:5]
            continue
        tf, block, normal, rhs, initial, _ = row
        weight = threshold / rms
        if for_pede:
            factor = 1. / math.sqrt(weight)
            block = [(v, sigma * factor, local, glob) for v, sigma, local, glob in block]
        yield tf, block, normal * weight, rhs * weight, initial * weight


def _converged(delta, errors, tolerance):
    return bool(np.all(np.abs(delta) + 1.96 * errors <= tolerance))


def _cross_validate(rows, spatial, keys, q, rules, bounds, tolerance):
    """Mean change of held-out detector RMS in µm. Each parent TF votes once."""
    folds = np.array_split(sorted({row[0] for row in rows}), rules["folds"])
    gains = []
    for group in folds:
        held = set(group)
        train = [i for i, row in enumerate(rows) if row[0] not in held]
        weighted = list(_weighted_rows([rows[i] for i in train], [spatial[i] for i in train]))
        n = sum(row[2] for row in weighted)[np.ix_(keys, keys)]
        b = sum(row[3] for row in weighted)[keys]
        delta, reduced, _ = _solve(n, b, q, rules["max_condition_number"])
        errors = np.sqrt(np.diag(versioned_pede._covariance(reduced, q)))
        # Test the step this training fold would actually take. A converged
        # geometry is retained unchanged, without fitting away detector noise.
        if _converged(delta, errors, tolerance):
            gains.extend([0.] * len(held))
            continue
        delta *= _scale(delta, bounds)
        score = {}
        for (tf, *_), (model, before, _) in zip(rows, spatial, strict=True):
            if tf in held:
                after = model[:, 0] - model[:, 1:] @ delta
                gain = 1000. * (before - np.sqrt(np.mean(after**2)))
                score.setdefault(tf, []).append(gain)
        gains.extend(np.mean(values) for values in score.values())
    return float(np.mean(gains)), float(np.std(gains, ddof=1) / np.sqrt(len(gains)))


def _sigma_scale(rows, keys, delta):
    """Avoid Pede's hard local rejection before the first global solve.

    A large initial displacement can make even a correct association have
    enormous local chi-square. A *single* factor for the whole set leaves
    the constrained optimum unchanged, and scales every marginal error by
    that factor. Test both ends of the linear step (cost is convex).
    This protects the solver only. _pede checks the unscaled errors.
    """
    worst = 0.
    for _, block, normal, rhs, initial in rows:
        alt = initial - 2*delta@rhs[keys] + delta@normal[np.ix_(keys, keys)]@delta
        worst = max(worst, max(initial, alt)/(len(block)-4))
    return max(1., math.sqrt(worst/8.))


def _result(stage, rows, rms, n_geometry, n_tracking):
    parents = len({tf for tf, *_ in rows})
    full_tfs = len({tf for tf, block, *_ in rows if len(block) == 2*n_tracking})
    dof = sum(len(block) - 4 for _, block, *_ in rows)
    metrics = dict(mille_ndf_sum=dof, chi2_ndf=sum(row[4] for row in rows)/dof if dof else None,
                   residual_rms_mm=rms, parent_tfs=parents, common_tfs=full_tfs, rank=None, condition_number=None,
                   cv_rms_gain_um=None, cv_rms_se_um=None, damping=None, pede_status=None, sigma_scale=None)
    return dict(status="unobservable", reason="", stage=stage, next_stage=stage, tracks=len(rows),
                axes=[], labels=[], delta=[[0.]*6 for _ in range(n_geometry)],
                errors=[[None]*6 for _ in range(n_geometry)],
                covariance=[], metrics=metrics)


def _stage(rows, identity, mapping, x, build, timeout, rules, result):
    stage, metrics = result["stage"], result["metrics"]
    if metrics["parent_tfs"] < rules["min_common"]:
        raise _Weak("Too few independent parent TFs with accepted tracks")
    keys, labels, q, constraints = _model(identity, x, mapping, stage)
    if any(sum(any(label in row[3] for row in block) for _, block, *_ in rows) < 5 for label in labels):
        raise _Weak("Fewer than five tracks for an active Pede parameter")
    spatial = [_spatial_model(row[1], labels, row[5]) for row in rows]
    weighted = list(_weighted_rows(rows, spatial, for_pede=build is not None))
    metrics["downweighted_tracks"] = sum(a[4] < b[4] for a, b in zip(weighted, rows))
    matrix = sum(row[2] for row in weighted)[np.ix_(keys, keys)]
    rhs = sum(row[3] for row in weighted)[keys]
    delta, reduced, cond = _solve(matrix, rhs, q, rules["max_condition_number"])
    cov = versioned_pede._covariance(reduced, q)
    if not np.isfinite(cov).all() or np.any(np.diag(cov) <= 0):
        raise ValueError("Invalid constrained covariance")
    errors = np.sqrt(np.diag(cov))
    metrics.update(rank=q.shape[1], condition_number=cond)
    result.update(labels=labels, axes=list(STAGES[stage]), covariance=cov.tolist())
    for k, error in zip(labels, errors):
        layer, axis = mapping[k]
        result["errors"][layer][mosaix.AXES.index(axis)] = float(error)

    def limits(key):
        return np.array([rules[key][mapping[k][1]] for k in labels])

    metrics["max_error_by_axis"] = {
        a: float(max(error for key, error in zip(labels, errors) if mapping[key][1] == a))
        for a in result["axes"]}
    weak = [a for a, error in metrics["max_error_by_axis"].items() if error > rules["max_error"][a]]
    if weak:
        raise _Weak("Unresolved parameter uncertainty for " + ", ".join(weak))
    # Do not release tilt axes whose uncertainty alone would preclude convergence.
    if stage == SIX_AXIS and np.any(1.96 * errors > limits("max_plateau_bound")):
        raise _Weak("Six-axis uncertainty exceeds convergence tolerance")
    bounds = limits("max_increment")
    # Constrain even opposite neighbouring X changes to leave at least 40% of the gap.
    gap = float(np.min(np.diff(x)))
    for i, k in enumerate(labels):
        if mapping[k][1] == "X":
            bounds[i] = min(bounds[i], .3 * gap)
    tolerance = limits("max_plateau_bound")
    gain, se = _cross_validate(rows, spatial, keys, q, rules, bounds, tolerance)
    if not (math.isfinite(gain) and math.isfinite(se)):
        raise ValueError("Nonfinite validation score")
    sigma_scale = _sigma_scale(weighted, keys, delta)
    metrics.update(sigma_scale=sigma_scale)
    metrics.update(cv_rms_gain_um=gain, cv_rms_se_um=se)
    status = ["0"]
    if build is not None:
        delta, status = _pede(weighted, labels, constraints, delta, errors, q.shape[1], build, timeout, sigma_scale)
        metrics["pede_status"] = status[0]
        # The proposal is the undamped fit, even for a small or rejected step.
        # Only delta below can move the geometry. Unfitted axes stay missing.
        result["proposal"] = [[None]*6 for _ in x]
        for k, value in zip(labels, delta):
            layer, axis = mapping[k]
            result["proposal"][layer][mosaix.AXES.index(axis)] = float(value)
        if status[0] != "0":
            metrics["warning"] = " ".join(status[1:])
    scale = _scale(delta, bounds)
    metrics.update(damping=scale, max_shift_mm=0., max_rotation_rad=0.)
    for value, k in zip(delta, labels):
        key = "max_rotation_rad" if mapping[k][1].startswith("R") else "max_shift_mm"
        metrics[key] = max(metrics[key], abs(float(value)))

    bounded = _converged(delta, errors, tolerance)
    metrics["geometry_converged"] = bounded
    # Only this known warning is advisory, after independent agreement on
    # every correction, uncertainty, constraint and the full solution rank.
    verified = status[0] == "0" or (status[0] == "1" and
                metrics["warning"] == "Ended with warnings (bad measurements)")
    if not verified:
        result.update(status="rejected", reason="Unrecognized Pede warning")
    elif gain + rules["min_significance"] * se < -1.e-9:
        result.update(status="geometry_converged" if bounded else "rejected",
                      reason="Held-out spatial RMS worsened")
    elif bounded:
        result.update(status="stable", reason="Geometry within tolerance and spatial validation passed")
    else:
        result.update(status="update", reason="Correction outside geometry tolerance")
        for k, value in zip(labels, delta):
            layer, axis = mapping[k]
            result["delta"][layer][mosaix.AXES.index(axis)] = float(value * scale)


def _evaluate(directory, layer_x_mm, build, stage, policy, timeout):
    rules = validate_policy(policy)
    if type(stage) is not int or stage not in (FOUR_AXIS, SIX_AXIS):
        raise ValueError("Invalid alignment stage")
    root = Path(directory).resolve()
    identity = mosaix.settings(root/"alignment.json")
    x = list(layer_x_mm)
    active = identity.get("active_layers", list(range(LAYERS)))
    fixed, targets = mosaix.layer_sets(identity)
    if (identity.get("mode") != "xyzrxyz" or sorted(fixed + targets) != active
            or not MIN_LAYERS <= len(x) <= MAX_LAYERS or max(active) >= len(x)
            or any(not math.isfinite(v) for v in x) or not np.all(np.diff(x) > 0)):
        raise ValueError("Set replay requires a rigid model covering the tracking layers in the geometry")
    mosaix_gauge.basis(identity, x)
    mapping = mosaix.model(identity)
    rows, rms = _sample(root, identity, mapping)
    trials = []

    def solve(level):
        result = _result(level, rows, rms, len(x), len(active))
        try:
            _stage(rows, identity, mapping, x, build, timeout, rules, result)
        except _Weak as exc:
            result["reason"] = str(exc)
        trials.append(dict(stage=level, status=result["status"], reason=result["reason"],
                           **result["metrics"]))
        return result

    result = solve(stage)
    if stage == FOUR_AXIS and result["status"] == "stable":
        # Probe tilts only after X/Y/Z/Rx converge. Once a tilt update has
        # been used, a later loss of those axes must never certify the set.
        full = solve(SIX_AXIS)
        if full["status"] == "unobservable":
            result["reason"] += ". Ry/Rz held: " + full["reason"]
        else:
            result = full
    result["trials"] = trials
    return result


def fit_set(directory, layer_x_mm, build, *, stage=FOUR_AXIS, policy=None, timeout=120):
    """Use Pede in production. 'update' is provisional until a new ACTS replay."""
    if type(timeout) not in (float, int) or not 0 < timeout < math.inf:
        raise ValueError("Invalid Pede timeout")
    return _evaluate(directory, layer_x_mm, Path(build).resolve(), stage, policy, timeout)


def diagnose_set(directory, layer_x_mm, *, stage=FOUR_AXIS, policy=None):
    """Exploratory linear prediction only. Never produce an applicable step."""
    out = _evaluate(directory, layer_x_mm, None, stage, policy, None)
    out["linear_status"] = out["status"]
    out.update(status="diagnostic", delta=[[0.]*6 for _ in out["delta"]])
    return out

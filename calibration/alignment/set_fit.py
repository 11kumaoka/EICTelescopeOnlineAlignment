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
from research_common import digest


STAGES = (("Y", "Z"), ("Y", "Z", "Rx"), ("X", "Y", "Z", "Rx"), mosaix.AXES)
_DEFAULTS = dict(
    min_common=15, folds=5, min_significance=3., min_chi_gain=.01, max_cv_loss=.1,
    max_condition_number=1.e8, max_chi2_ndf=1.25,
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
            mosaix.check_measurement_layers(event, block, mapping)
        if any(not all(math.isfinite(v) for v in (value, sigma, *local.values(), *cols.values()))
               or sigma <= 0 or not local.keys() <= {1, 2, 3, 4}
               for value, sigma, local, cols in block):
            raise ValueError("Invalid set equation")
        normal, rhs, cost = mille.profile(block, list(mapping), require_global_rank=False)
        if not (np.isfinite(normal).all() and np.isfinite(rhs).all()
                and math.isfinite(cost) and cost >= -1.e-7):
            raise ValueError("Non-finite or invalid profiled Mille equation")
        rows.append((tf, block, normal, rhs, max(cost, 0.)))
    return rows, rms


def _model(identity, x, mapping, stage):
    """Restrict the exact same all-layer gauge to the chosen axes."""
    keys = [i for i, (_, axis) in enumerate(mapping.values()) if axis in STAGES[stage]]
    labels = [list(mapping)[i] for i in keys]
    q = mosaix_gauge.basis(identity, x)[keys]
    q = q[:, np.any(q != 0, axis=0)]
    # Each constraint is specific to one axis. Never fix a reference sensor.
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


def _pede(root, rows, labels, constraints, expected, errors, rank, build, timeout, sigma_scale):
    # Every solver file lives inside the owning set's scratch directory.
    with TemporaryDirectory(dir=root, prefix="pede-") as folder:
        job = Path(folder)
        binary = job/"stage.bin"
        _write_stage(binary, rows, labels, sigma_scale)
        sha = digest(binary)
        values, status, _ = versioned_pede.run_pede(
            binary, sha, job, labels, build, timeout, {"kind": "set-local"},
            constraints=constraints, presigma=0.)
        checked, reported = mosaix.parse_result(job/"millepede.res", {k: None for k in labels})
        log = (job/"millepede.log").read_text()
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


def _weighted_rows(rows, *, for_pede=False):
    """One Huber weight per track. Preserve coherent shifts across a whole Set."""
    costs = [row[4] / (len(row[1]) - 4) for row in rows]
    threshold = max(8., float(np.median(costs)))
    for row, cost in zip(rows, costs):
        if cost <= threshold:
            yield row
            continue
        tf, block, normal, rhs, initial = row
        weight = math.sqrt(threshold / cost)
        if for_pede:
            # A single factor for all coordinates commutes with profiling the track.
            factor = 1. / math.sqrt(weight)
            block = [(v, sigma * factor, local, glob) for v, sigma, local, glob in block]
        yield tf, block, normal * weight, rhs * weight, initial * weight


def _cross_validate(rows, keys, q, rules, bounds):
    """Score the same accepted tracks as Pede, with one vote per held-out TF."""
    folds = np.array_split(sorted({row[0] for row in rows}), rules["folds"])
    gains = []
    for group in folds:
        held = set(group)
        # Estimate weights on the training TFs alone. Score original, unweighted data.
        train = list(_weighted_rows([row for row in rows if row[0] not in held]))
        n = sum(row[2] for row in train)[np.ix_(keys, keys)]
        b = sum(row[3] for row in train)[keys]
        delta, _, _ = _solve(n, b, q, rules["max_condition_number"])
        delta *= _scale(delta, bounds)
        score = {}
        for tf, block, normal, rhs, _ in rows:
            if tf in held:
                # Two coordinates per measured layer minus four local track parameters.
                gain = (2*delta@rhs[keys] - delta@normal[np.ix_(keys, keys)]@delta) / (len(block)-4)
                score.setdefault(tf, []).append(gain)
        gains.extend(np.mean(values) for values in score.values())
    return float(np.mean(gains)), float(np.std(gains, ddof=1) / np.sqrt(len(gains)))


def _sigma_scale(rows, keys, delta):
    """Avoid Pede's hard local rejection before the first global solve.

    A large initial displacement can make even a correct association have
    enormous local chi-square. A *single* factor for the whole set leaves
    the constrained optimum unchanged, and scales every marginal error by
    that factor. Test both ends of the linear step (cost is convex). No
    scaled fit may certify stability. CV and all cuts use original errors.
    """
    worst = 0.
    for _, block, normal, rhs, initial in rows:
        alt = initial - 2*delta@rhs[keys] + delta@normal[np.ix_(keys, keys)]@delta
        worst = max(worst, max(initial, alt)/(len(block)-4))
    return max(1., math.sqrt(worst/8.))


def _result(stage, rows, rms):
    parents = len({tf for tf, *_ in rows})
    full_tfs = len({tf for tf, block, *_ in rows if len(block) == 12})
    dof = sum(len(block) - 4 for _, block, *_ in rows)
    metrics = dict(chi2_ndf=sum(row[4] for row in rows)/dof if dof else None,
                   residual_rms_mm=rms, parent_tfs=parents, common_tfs=full_tfs, rank=None, condition_number=None,
                   cv_gain=None, cv_gain_se=None, damping=None, pede_status=None, sigma_scale=None)
    return dict(status="unobservable", reason="", stage=stage, next_stage=stage, tracks=len(rows),
                axes=[], labels=[], delta=[[0.]*6 for _ in range(6)], errors=[[None]*6 for _ in range(6)],
                covariance=[], metrics=metrics)


def _stage(root, rows, identity, mapping, x, build, timeout, rules, result):
    stage, metrics = result["stage"], result["metrics"]
    if metrics["parent_tfs"] < rules["min_common"]:
        raise _Weak("Too few independent parent TFs with accepted tracks")
    keys, labels, q, constraints = _model(identity, x, mapping, stage)
    if any(sum(any(label in row[3] for row in block) for _, block, *_ in rows) < 5 for label in labels):
        raise _Weak("Fewer than five tracks for an active Pede parameter")
    weighted = list(_weighted_rows(rows, for_pede=build is not None))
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
        a: max(row[mosaix.AXES.index(a)] for row in result["errors"]) for a in result["axes"]}
    weak = [a for a, error in metrics["max_error_by_axis"].items() if error > rules["max_error"][a]]
    if weak:
        raise _Weak("Unresolved parameter uncertainty for " + ", ".join(weak))
    bounds = limits("max_increment")
    # Constrain even opposite neighbouring X changes to leave at least 40% of the gap.
    gap = float(np.min(np.diff(x)))
    for i, k in enumerate(labels):
        if mapping[k][1] == "X":
            bounds[i] = min(bounds[i], .3 * gap)
    gain, se = _cross_validate(rows, keys, q, rules, bounds)
    if not (math.isfinite(gain) and math.isfinite(se)):
        raise ValueError("Nonfinite validation score")
    sigma_scale = _sigma_scale(weighted, keys, delta)
    metrics.update(sigma_scale=sigma_scale)
    metrics.update(cv_gain=gain, cv_gain_se=se)
    status = ["0"]
    if build is not None:
        delta, status = _pede(root, weighted, labels, constraints, delta, errors, q.shape[1], build, timeout, sigma_scale)
        metrics["pede_status"] = status[0]
        # The proposal is the undamped fit, even for a small or rejected step.
        # Only delta below can move the geometry. Unfitted axes stay missing.
        result["proposal"] = [[None]*6 for _ in range(6)]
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

    lower = gain - rules["min_significance"] * se
    metrics["cv_lower"] = lower
    bounded = bool(np.all(np.abs(delta) + 1.96 * errors <= limits("max_plateau_bound")))
    metrics["geometry_converged"] = bounded
    # An early, incomplete model can have large residuals. A known high-chi2
    # warning can only initiate a local trial, never certify a stable geometry.
    ok_trial = status[0] == "0" or (status[0] == "1" and
                metrics["warning"] == "Ended with warnings (bad measurements)")
    if ok_trial and lower > rules["min_chi_gain"]:
        result.update(status="update", reason="Held-out TFs favor a local trial")
        for k, value in zip(labels, delta):
            layer, axis = mapping[k]
            result["delta"][layer][mosaix.AXES.index(axis)] = float(value * scale)
    elif (status[0] == "0" and sigma_scale == 1.
          and metrics["chi2_ndf"] <= rules["max_chi2_ndf"] and lower >= -rules["max_cv_loss"]
          and bounded):
        result.update(status="stable", reason="Bounded shifts and validated residuals")
    else:
        reasons = []
        if status[0] != "0":
            reasons.append("Pede warning")
        if sigma_scale > 1.:
            reasons.append("Trial-only error scaling")
        if metrics["chi2_ndf"] > rules["max_chi2_ndf"]:
            reasons.append("Large residual chi-square")
        if lower < -rules["max_cv_loss"]:
            reasons.append("Validation loss")
        if not bounded:
            reasons.append("Shift not bounded")
        result.update(status="rejected", reason=". ".join(reasons))


def _evaluate(directory, layer_x_mm, build, stage, policy, timeout):
    rules = validate_policy(policy)
    if type(stage) is not int or not 0 <= stage < len(STAGES):
        raise ValueError("Invalid alignment stage")
    root = Path(directory).resolve()
    identity = mosaix.settings(root/"alignment.json")
    if (identity.get("fixed_layers") != [] or identity.get("mode") != "xyzrxyz"
            or identity["target_layers"] != list(range(6))):
        raise ValueError("Set replay requires all six movable rigid layers")
    x = list(layer_x_mm)
    mosaix_gauge.basis(identity, x)
    mapping = mosaix.model(identity)
    rows, rms = _sample(root, identity, mapping)
    trials, best, first_rejection, proposal = [], None, None, None
    for level in range(stage, len(STAGES)):
        result = _result(level, rows, rms)
        try:
            _stage(root, rows, identity, mapping, x, build, timeout, rules, result)
        except _Weak as exc:
            result["reason"] = str(exc)
        trials.append(dict(stage=level, status=result["status"], reason=result["reason"],
                           **result["metrics"]))
        if result["status"] == "update":
            # A transverse step can absorb part of a beam-axis error. For
            # large residuals compare the richer observable models on the
            # same held-out TFs before spending another ACTS replay.
            if (proposal is None or result["metrics"]["cv_lower"]
                    > proposal["metrics"]["cv_lower"] + rules["min_chi_gain"]):
                proposal = result
            if result["metrics"]["chi2_ndf"] <= rules["max_chi2_ndf"]:
                break
            continue
        if result["status"] == "unobservable":
            if proposal is not None:
                break
            if best is not None:
                best["reason"] += ". Higher axes frozen: " + result["reason"]
                result = best
            elif first_rejection is not None:
                result = first_rejection
            elif level > 0:
                # A previously measured axis can be lost after retracking.
                result = _evaluate(root, x, build, 0, rules, timeout)
                trials.extend(result.pop("trials"))
            break
        if result["status"] == "stable":
            best, first_rejection = result, None
        else:
            # An observable but disfavored higher model cannot silently certify
            # a lower one. A larger model may explain the poor fit.
            best = None
            first_rejection = first_rejection or result
    if proposal is not None:
        result = proposal
    result["trials"] = trials
    return result


def fit_set(directory, layer_x_mm, build, *, stage=0, policy=None, timeout=120):
    """Use Pede in production. 'update' is provisional until a new ACTS replay."""
    if type(timeout) not in (float, int) or not 0 < timeout < math.inf:
        raise ValueError("Invalid Pede timeout")
    return _evaluate(directory, layer_x_mm, Path(build).resolve(), stage, policy, timeout)


def diagnose_set(directory, layer_x_mm, *, stage=0, policy=None):
    """Exploratory linear prediction only. Never produce an applicable step."""
    out = _evaluate(directory, layer_x_mm, None, stage, policy, None)
    out["linear_status"] = out["status"]
    out.update(status="diagnostic", delta=[[0.]*6 for _ in range(6)])
    return out

"""Bootstrap a fresh measured replay from pre-CKF RecHits of a static v0 run.

Estimate relative transverse layer offsets / rolls before fitting track-scale
corrections. The training and evaluation sets are partitioned by parent TF.
Nothing in this module publishes or edits the source geometry.
"""
import copy
import hashlib
import json
from pathlib import Path

import numpy as np

from calibration.alignment.mosaix_coarse import Pairs, estimate, rotation
from geometry.mosaix import Geometry, decode


def _read(path):
    return json.loads(Path(path).read_bytes())


def _digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as src:
        for buf in iter(lambda: src.read(2**20), b""):
            h.update(buf)
    return h.hexdigest()


def _check(ok, reason):
    if not ok:
        raise ValueError(reason)


def sample(source, original):
    """Keep each child intact. Never require an accepted seed or track."""
    source = Path(source)
    verify = _read(source / "verification.json")
    manifest = _read(source / "manifest.json")
    _check(verify.get("passed") and verify["geometry_version"] == 0 and
           verify["run_id"] == source.name and manifest["config"]["run_number"] == 93 and
           manifest["config"]["geometry"]["pose"] == "corrected" and
           _read(source / "state.json")["manifest_sha256"] == _digest(source / "manifest.json"),
           "Require a verified static Run 93 replay")
    for name in ("geometry.json", "pixel_mask.json"):
        _check(_digest(source / name) == manifest["sha256"][name] == _digest(original / name),
               f"Coarse source has a different {name}")
    config = _read(original / "geometry.json")
    geom = Geometry(config, pose="corrected")
    x = np.array(config["layer_x_mm"])
    _check(x.shape == (6,) and np.all(np.diff(x) > 0), "Need six ordered planes")
    digest = hashlib.sha256()
    events, seen = [], set()
    with (source / "children.jsonl").open("rb") as stream:
        for line in stream:
            digest.update(line)
            row = json.loads(line)
            key = row["tfID"], row["eventID"]
            _check(key not in seen and row["run"] == 93 and row["alignmentVersion"] == 0,
                   "Mixed versions, runs or duplicate events")
            seen.add(key)
            if row["nLayers"] < 6:
                continue
            layers = [[] for _ in range(6)]
            for hit in row["recHits"]:
                layer, tile, _, _ = decode(hit["cellID"])
                xx, y, z = hit["positionMM"]
                _check(abs(xx-x[layer]) < .0001 and np.isfinite([y,z,hit["timeNS"]]).all(),
                       "Invalid hit position or unsupported tilted sensor")
                layers[layer].append((y,z,hit["timeNS"],tile))
            if all(layers):
                events.append((key[0],layers))
    _check(len(seen) == verify["events"] and events, "Incomplete or empty child journal")
    events.sort(key=lambda e:e[0])
    return geom, events, digest.hexdigest()


def _weights(x):
    return (x-x[0])/(x[-1]-x[0])


def _projection(x):
    design = np.column_stack([np.ones(6), _weights(x)])
    return np.eye(6) - design @ np.linalg.pinv(design)


def _pairs(events, x):
    """Use all plausible simultaneous pairs at the two ends, including clutter."""
    u = _weights(x)
    idx = 0
    hits = {k: [] for k in range(1,5)}
    for _, layers in events:
        for y0,z0,t0,_ in layers[0]:
            for y5,z5,t5,_ in layers[5]:
                if abs(t5-t0)>50000 or (y5-y0)**2+(z5-z0)**2 > (.12*(x[5]-x[0]))**2:
                    continue
                for k, rows in hits.items():
                    yp, zp = y0+u[k]*(y5-y0), z0+u[k]*(z5-z0)
                    for y,z,t,_ in layers[k]:
                        if max(t0,t5,t)-min(t0,t5,t) <= 50000:
                            rows.append((idx,y,z,yp,zp))
                idx += 1
    for k, rows in hits.items():
        _check(len(rows)>=100, "Insufficient pre-CKF matches")
        v = np.asarray(rows)
        yield k, Pairs(v[:,0].astype(int), v[:,1:3], v[:,3:5], None)


def _layer_fit(events, x, pivots):
    # L0/L5 only define temporary interpolation lines. Remove translation,
    # global slope and common roll from the final six-plane corrections.
    delta, roll = np.zeros((6,2)), np.zeros(6)
    fits = {}
    for k, pairs in _pairs(events,x):
        a, _ = estimate(pairs, pivots[k])
        _check(a["matched"]>=100, "Weak layer correlation")
        fits[k] = a
        delta[k] = a["translation_mm"][1:]
        roll[k] = a["rotation_vector_rad"][0]
    # Rotate the entire transformed apparatus back by its mean roll.
    mean = roll.mean()
    delta = _projection(x) @ ((pivots + delta) @ rotation(-mean).T - pivots)
    roll -= mean
    _check(np.max(np.abs(delta)) < 4 and np.max(abs(roll)) < .08,
           "Bootstrapping would exceed the validated telescope envelope")
    return delta, roll, fits


def _lines(events, x, shifts, turns, pivots):
    """Freeze unique, time-compatible six-point associations for scoring."""
    u = _weights(x)
    matrices = np.array([rotation(a) for a in turns])
    offset = pivots+shifts-np.einsum("nij,nj->ni", matrices,pivots)
    points, tiles, parents = [], [], []
    for tf,layers in events:
        groups = []
        for k,group in enumerate(layers):
            (a,b),(c,d) = matrices[k]
            dy,dz = offset[k]
            groups.append([(a*y+b*z+dy,c*y+d*z+dz,t,tile) for y,z,t,tile in group])
        options = []
        for first in groups[0]:
            y,z,t,_ = first
            for last in groups[5]:
                row = [first]
                for k in range(1,5):
                    yp,zp = y+u[k]*(last[0]-y), z+u[k]*(last[1]-z)
                    close = [h for h in groups[k] if (h[0]-yp)**2+(h[1]-zp)**2 < .40**2]
                    if len(close)!=1:
                        break
                    row.extend(close)
                if len(row)==5:
                    options.append(row+[last])
        if len(options)!=1:
            continue
        row = options[0]
        times = [h[2] for h in row]
        if max(times)-min(times)<=50000:
            points.append([h[:2] for h in row])
            tiles.append([h[3] for h in row])
            parents.append(tf)
    return np.asarray(points),np.asarray(tiles),np.asarray(parents)


def _shape_fit(p, direction, projection):
    """Fit a symmetric outward displacement along each bank's column axis (mm)."""
    r = projection@p
    jac = projection@direction
    _check(np.sum(jac**2)>50, "Too few tracks crossing the central boundary")
    w = 1.
    for _ in range(15):
        d = -np.sum(w*jac*r)/np.sum(w*jac**2)
        w = np.minimum(1.,.015/np.maximum(np.linalg.norm(r+d*jac,axis=-1),1e-9))[...,None]
    _check(np.isfinite(d) and abs(d)<.15,"Implausible central gap correction")
    return float(d)


def _stats(p, proj):
    rms = 1000*np.linalg.norm(proj@p,axis=(1,2))/np.sqrt(6)
    return dict(candidates=len(p), median_um=float(np.median(rms)),
                below_20_um=int(sum(rms<20)), below_100_um=int(sum(rms<100)))


def scattering(points, x, pitch, thickness, momenta=(1.,2.,3.5,5.)):
    """Sensitivity only. Silicon-equivalent Highland kicks, beta=1, |z|=1.

    Use 4 independent straight-line contrasts per coordinate. Eliminating
    the two line parameters before whitening avoids treating fitted points
    as independent. No material is silently added to the native Mille fit.
    """
    design = np.column_stack([np.ones(6), x-x[0]])
    basis = np.linalg.qr(design, mode="complete")[0][:,2:]
    lever = np.maximum(0.,x[:,None]-x[None,:])
    tau = thickness / 93.70
    _check(tau>0 and np.isfinite(tau), "Invalid silicon thickness")
    projected = basis.T @ points
    result = []
    for momentum in (None, *momenta):
        if momentum is not None:
            _check(momentum>0 and np.isfinite(momentum), "Invalid momentum")
        theta = .0136*np.sqrt(tau)*(1+.038*np.log(tau))/momentum if momentum else 0.
        chi = np.zeros(len(points))
        for i, size in enumerate(pitch):
            cov = np.eye(6)*(size**2/12)+(theta**2)*(lever@lever.T)
            whitened = np.linalg.solve(np.linalg.cholesky(basis.T@cov@basis),projected[:,:,i].T)
            chi += np.sum(whitened**2,axis=0)
        result.append(dict(momentum_gev_c=momentum,theta_mrad=float(theta*1000),
                           median_chi2_ndf=float(np.median(chi)/8),
                           below_chi2_ndf_3=int(sum(chi<24))))
    return result


def measurement_scan(points, x, pitch, thickness, scales=(.8,1.,1.2)):
    """Vary the transverse measurement errors alone, with scattering off."""
    results = []
    for scale in scales:
        _check(np.isfinite(scale) and scale>0, "Invalid measurement error scale")
        errors = np.asarray(pitch)*scale
        row, = scattering(points,x,errors,thickness,momenta=())
        results.append(dict(sigma_scale=scale, sigma_um=(1000*errors/np.sqrt(12)).tolist(),
                            median_chi2_ndf=row["median_chi2_ndf"],
                            below_chi2_ndf_3=row["below_chi2_ndf_3"]))
    return results


def fit(geom, events, split=50000, use_shape=True):
    cfg = geom.config
    training = [v for v in events if v[0]<split]
    testing = [v for v in events if v[0]>=split]
    _check(training and testing, "Need disjoint training and validation parent TFs")
    _check(len(cfg["updates"]) == 1 and "tile_poses" in cfg, "Expected a single corrected v0 pose")
    x = np.array(cfg["layer_x_mm"])
    proj = _projection(x)
    pivots = np.array([geom.layer_pose(i).translation[1:] for i in range(6)])
    delta,roll,fits = _layer_fit(training,x,pivots)
    # Do not insert a new rigid correction for a few microns of residual noise.
    move = bool(np.max(abs(delta))>.030 or np.max(abs(roll))>.003)
    if not move:
        delta *= 0
        roll *= 0
    p, tiles, parents = _lines(events,x,delta,roll,pivots)
    train = parents<split
    test = ~train
    _check(sum(train)>=100 and sum(test)>=100, "Too few unique six-layer candidates")
    cfg = copy.deepcopy(cfg)
    if move:
        for k in range(6):
            old = cfg["updates"][0].get(str(k),dict(translation_mm=[0.,0.,0.], rotation_vector_rad=[0.,0.,0.]))
            _check(not any(old["rotation_vector_rad"][1:]), "Cannot compose a transverse fit with tilted planes")
            cfg["updates"][0][str(k)] = dict(translation_mm=[old["translation_mm"][0],*(pivots[k]+delta[k]).tolist()],
                    rotation_vector_rad=[float(old["rotation_vector_rad"][0]+roll[k]),0.,0.])
        # Use the same hits for the held-out comparison, undoing only the trial transformation.
        before = np.stack([(p[:,k]-pivots[k]-delta[k])@rotation(roll[k])+pivots[k] for k in range(6)],axis=1)
        _check(_stats(p[test],proj)["median_um"] < .95*_stats(before[test],proj)["median_um"],
               "Independent check rejected the layer correction")
    else:
        before = p
    trial = Geometry(cfg,pose="corrected")
    signs = np.sign(np.arange(12)%6 - 2.5)
    # Use the layer frame, not a hard-coded sign for the flipped DAQ plane.
    axes = np.array([np.array(trial.layer_pose(k).rotation)[1:,0] for k in range(6)])
    direction = axes[None,:,:] * signs[tiles][...,None]
    d = _shape_fit(p[train],direction[train],proj)
    adjusted = p+d*direction
    base, candidate = _stats(p[test],proj),_stats(adjusted[test],proj)
    shape = (use_shape and abs(d)>.005 and candidate["median_um"]<base["median_um"] and
             candidate["below_20_um"]>base["below_20_um"])
    if shape:
        for tile,placement in enumerate(cfg["tile_poses"]):
            placement["center_mm"][0] += float(signs[tile]*d)
    final = adjusted if shape else p
    physical = Geometry(cfg,pose="corrected")
    physical.compact(acts_metadata=True)
    size = physical.tile_size_mm
    centers = [v["center_mm"] for v in cfg["tile_poses"]]
    gaps = [1000*(centers[i+1][0]-centers[i][0]-size[0]) for i in range(5)]
    # Use physical column direction after applying the plane flip. Scoring
    # subgroups uses the same associations and never feeds back into d.
    side = np.sign(direction[...,0])
    crossing = np.min(side,axis=1) != np.max(side,axis=1)
    groups = {}
    for name, mask in (("crossing",crossing),("same_side",~crossing)):
        subset = test & mask
        if subset.any():
            groups[name] = dict(before=_stats(p[subset],proj), after=_stats(final[subset],proj))
    report = dict(split_tf=split, training_candidates=int(sum(train)), layer_fits=fits,
                  shape_holdout_by_bank=groups,
                  layer_applied=move, layer_deltas_mm=delta.tolist(), roll_rad=roll.tolist(),
                  central_applied=shape, trial_outward_um=d*1000, gaps_um=gaps,
                  holdout_before=_stats(before[test],proj), holdout_layers=base,
                  holdout_trial=candidate, holdout_final=_stats(final[test],proj),
                  measurement_sensitivity=measurement_scan(final[test],x,cfg["pixel_pitch_mm"],cfg["sensor_thickness_mm"]),
                  scattering_sensitivity=scattering(final[test],x,cfg["pixel_pitch_mm"],cfg["sensor_thickness_mm"]))
    return cfg,report


def prepare(source, original, folder, split=50000, use_shape=True):
    geom,events,digest = sample(source,original)
    cfg,report = fit(geom,events,split,use_shape=use_shape)
    report.update(source_id=Path(source).name, child_sha256=digest,
                  geometry_sha256=_digest(original/"geometry.json"), schema="mosaix-bootstrap-v1")
    for name,value in [("bootstrap.json",report),("geometry.json",cfg)]:
        with (folder/name).open("x") as out:
            json.dump(value,out,indent=2,allow_nan=False)
            out.write("\n")
    return report


def preset(original, folder):
    """Apply the independently scored Run 93 central gap only to its exact baseline."""
    report = _read(Path(__file__).parent/"config/run93_bootstrap.json")
    _check(_digest(original/"geometry.json")==report["geometry_sha256"] and
           report["central_applied"] and not report["layer_applied"] and
           report["holdout_final"]["median_um"] < report["holdout_before"]["median_um"],
           "The Run 93 preset does not match this baseline. Supply --coarse-from.")
    cfg = Geometry(_read(original/"geometry.json"),pose="corrected").config
    for tile,placement in enumerate(cfg["tile_poses"]):
        side = -1 if tile%6 < 3 else 1
        placement["center_mm"][0] += side*report["trial_outward_um"]*.001
    Geometry(cfg,pose="corrected").compact(acts_metadata=True)
    for name,value in [("bootstrap.json",report),("geometry.json",cfg)]:
        with (folder/name).open("x") as out:
            json.dump(value,out,indent=2,allow_nan=False)
            out.write("\n")
    return report

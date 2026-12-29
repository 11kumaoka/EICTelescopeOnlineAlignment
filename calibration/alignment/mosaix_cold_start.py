"""Reconstruct relative plane poses from time-selected raw cluster membership."""
import hashlib
import json
from pathlib import Path

import numpy as np

from calibration.alignment.mosaix_bootstrap import (
    _check, _digest, _lines, _projection, _read, _shape_fit, _stats,
)
from calibration.alignment.mosaix_coarse import rotation
from calibration.alignment.mosaix_envelope import fit_air_envelope
from geometry.mosaix import Geometry, decode

NOMINAL = Path(__file__).with_name("config") / "run93_nominal.json"
WINDOW_NS = 50_000
SEARCH_MM = 50.
MIN_MATCHES = 100


def raw_sample(journal, geom, run_number):
    """Use distinct pixel centers. Do not read fitted positions, seeds or trajectories."""
    frames = [[geom.tile_pose(i,j) for j in range(12)] for i in range(6)]
    digest = hashlib.sha256()
    events, seen = [], set()
    with Path(journal).open("rb") as stream:
        for line in stream:
            digest.update(line)
            row = json.loads(line)
            key = row["tfID"], row["eventID"]
            _check(key not in seen and row["run"] == run_number and row["eventIdentification"] == "time" and
                   row["alignmentVersion"] == 0,
                   "Need unique time-selected children from one run")
            seen.add(key)
            if row["nLayers"] < 6:
                continue
            layers = [[] for _ in range(6)]
            raw = row["rawHits"]
            cursor = 0
            for hit in row["hits"]:
                count = len(hit["parentRawHitIndices"])
                _check(cursor == hit["firstChildRawHitIndex"] and count > 0 and cursor+count <= len(raw),
                       "Invalid raw cluster membership")
                group = raw[cursor:cursor+count]
                cursor += count
                pixels = {x[0] for x in group}
                i,j,_,_ = decode(group[0][0])
                _check(hit["layer"] == i, "Layer disagrees with raw CellID")
                sy,sz = 0.,0.
                for cell in pixels:
                    layer,tile,col,r = decode(cell)
                    _check((layer,tile)==(i,j), "Cluster crosses a tile boundary")
                    _,y,z = frames[i][j].apply(geom.pixel_local(col,r))
                    sy += y
                    sz += z
                time = hit["nominalWindow"]["relativeWindow"] * WINDOW_NS
                layers[i].append((sy/len(pixels),sz/len(pixels),time,j))
            _check(cursor == len(raw) and all(layers),"Incomplete six-layer raw child")
            events.append((key[0],layers))
    events.sort(key=lambda row:row[0])
    return events, len(seen), digest.hexdigest()


def _triples(events, k):
    triples = []
    for tf,layers in events:
        if len(layers[0])*len(layers[5])*len(layers[k]) > 32:
            continue
        for ya,za,ta,_ in layers[0]:
            for yb,zb,tb,_ in layers[5]:
                for ym,zm,tm,_ in layers[k]:
                    if max(ta,tb,tm)-min(ta,tb,tm) <= WINDOW_NS:
                        triples.append((tf,ya,za,(yb-ya),(zb-za),ym,zm))
    _check(len(triples) >= MIN_MATCHES, "Too few low-occupancy coincidences")
    tf,ya,za,dy,dz,ym,zm = np.asarray(triples).T
    return (np.unique(tf, return_inverse=True)[1], np.column_stack([ya, za]),
            np.column_stack([dy, dz]), np.column_stack([ym, zm]))


def _peak(residual, radius=SEARCH_MM, width=.2):
    # Count nearby triplets for each trial X, including peaks on bin boundaries.
    n = int(2*radius/width)+1
    ij = np.floor((residual+radius)/width).astype(int)
    keep = (ij[:,0]>=0)&(ij[:,0]<n)&(ij[:,1]>=0)&(ij[:,1]<n)
    bins = np.bincount(ij[keep,0]*n+ij[keep,1],minlength=n*n).reshape(n,n)
    scores = bins[:-1,:-1]+bins[1:,:-1]+bins[:-1,1:]+bins[1:,1:]
    index = np.argmax(scores)
    pos = np.array(divmod(int(index),n-1))
    peak = scores.flat[index]
    i,j = pos
    scores[max(0,i-4):i+5,max(0,j-4):j+5] = 0
    return int(peak),(pos+1)*width-radius,int(scores.max())


def plane_fit(events, x, k):
    """Locate a layer before narrow track windows can be used.

    The endpoint reference is temporary. Each parent contributes at most
    one triplet to the regression, including when it has several children.
    """
    tf, a, ray, m = _triples(events, k)
    span = x[-1]-x[0]
    slope = ray/span
    options = []
    lower = max(x[0]+12, x[k]-SEARCH_MM)
    upper = min(x[5]-12, x[k]+SEARCH_MM)
    for pos in np.arange(lower, upper+.01, 1.):
        score,offset,second = _peak(a-m+(pos-x[0])*slope)
        options.append((score,pos,offset,second))
    best, pos, delta, second = max(options, key=lambda row: row[0])
    _check(best >= MIN_MATCHES and second < .75*best, f"L{k} weak or ambiguous transverse peak")
    initial = float(pos)
    angle = 0.
    for gate in (.6, .5, .35, .25, .18, .12, .10, .09, .08, .08, .08, .08):
        rotated = m@rotation(angle).T
        residual = a + (pos-x[0])*slope - rotated - delta
        dist = np.hypot(*residual.T)
        best_dist = np.full(int(tf.max()+1),np.inf)
        np.minimum.at(best_dist,tf,dist)
        close = dist <= best_dist[tf]+.005
        count = np.bincount(tf[close], minlength=len(best_dist))
        use = close & (dist <= gate) & (count[tf] == 1)
        _check(use.sum() >= MIN_MATCHES,f"L{k} lacks unambiguous matches")
        # Solve the coupled dY, dZ, dRx and dX correction. The last
        # column comes from the two endpoint slopes of each event.
        J = np.zeros((use.sum(), 2, 4))
        J[:,:,0:2] = np.eye(2)
        J[:,:,2] = rotated[use,::-1]*[-1,1]
        J[:,:,3] = -slope[use]
        w = np.sqrt(np.minimum(1.,(.35*gate)/np.maximum(dist[use],1.e-12)))
        A = (J*w[:, None, None]).reshape(-1, 4)
        step, _, rank, s = np.linalg.lstsq(A, (residual[use]*w[:, None]).ravel(), rcond=None)
        _check(rank == 4 and s[0]/s[-1] < 1.e5, f"L{k} cannot separate beam depth from transverse shift")
        delta = delta+step[:2]
        angle += step[2]
        pos += step[3]
    spread = np.linalg.norm(slope[use].std(axis=0))
    _check(spread > .001,
           f"L{k} has too little angular spread to determine beam depth")
    _check(abs(pos-x[k]) <= SEARCH_MM and np.max(abs(delta)) <= SEARCH_MM and abs(angle)<.10,
           f"L{k} solution outside survey range")
    return dict(x_mm=float(pos),offset_mm=delta.tolist(),roll_rad=float(angle),
                peak_x_mm=initial, peak_count=best, runner_up=second, matched=int(use.sum()),
                slope_spread_mrad=float(spread*1000),
                median_residual_um=float(np.median(dist[use])*1000))


def _transform(raw, shifts, rolls):
    return np.stack(
        [raw[:, k] @ rotation(a).T + shifts[k] for k, a in enumerate(rolls)], axis=1)


def _refine(raw, x, shifts, rolls):
    """Jointly refine 4 depths, 8 transverse offsets and 5 relative rolls.

    Eliminate the intercept and slope of each ray before solving. The two
    ends set the temporary coordinate system, not a constraint on fine fits.
    """
    x, shifts, rolls = x.copy(), shifts.copy(), rolls.copy()
    for _ in range(6):
        p = _transform(raw, shifts, rolls)
        projection = _projection(x)
        residual = projection @ p
        slope = (x-x.mean()) @ p / np.sum((x-x.mean())**2)
        jac = np.zeros((*p.shape, 17))
        for k in range(1, 5):
            jac[:, k, :, k-1] = -slope
            jac[:, k, :, 4+2*(k-1):4+2*k] = np.eye(2)
        for k in range(1, 6):
            jac[:, k, :, 12+k-1] = (p[:, k]-shifts[k])[:, ::-1]*[-1, 1]
        J = (projection @ jac.reshape(len(p), 6, -1)).reshape(jac.shape)
        w = np.sqrt(.025/np.maximum(np.linalg.norm(residual, axis=2), .025))
        A = (J*w[..., None, None]).reshape(-1, 17)
        step, _, rank, s = np.linalg.lstsq(A, -(residual*w[..., None]).ravel(), rcond=None)
        _check(rank == 17 and s[0]/s[-1] < 1e5, "Insufficient angular or spatial coverage")
        x[1:5] += step[:4]
        shifts[1:5] += step[4:12].reshape(4, 2)
        rolls[1:] += step[12:]
    # Remove the undetermined common roll, transverse origin and slope.
    shifts = _projection(x) @ (shifts @ rotation(-rolls.mean()).T)
    return x, shifts, rolls-rolls.mean()


def fit(geom, events, split=50000):
    """Estimate a relative v0 without a single fitted track or calibrated hit."""
    cfg = geom.config
    x = np.asarray(cfg["layer_x_mm"], dtype=float)
    _check(x.shape == (6,) and np.all(np.diff(x)>0) and x[-1]-x[0]>24 and
           cfg["updates"] == [{}] and "tile_poses" in cfg, "Need six ordered, uncorrected planes")
    train = [v for v in events if v[0]<split]
    _check(len(train) >= MIN_MATCHES and len(events)-len(train) >= MIN_MATCHES,
           "Need separate training and validation data")
    pairs = {k: plane_fit(train, x, k) for k in range(1,5)}
    pos, delta, roll = x.copy(), np.zeros((6, 2)), np.zeros(6)
    for k, solution in pairs.items():
        pos[k], delta[k], roll[k] = solution["x_mm"], solution["offset_mm"], solution["roll_rad"]
    _check(np.all(np.diff(pos)>0), "Coarse peaks would exchange planes")
    p, tiles, parents = _lines(events, pos, delta, roll, np.zeros_like(delta))
    training, test = parents<split, parents>=split
    _check(len(np.unique(parents[training])) >= MIN_MATCHES and
           len(np.unique(parents[test])) >= MIN_MATCHES,
           "Need 100 independent parent TFs per sample with unique six-plane matches")
    # Keep the candidate set identical for all scores, including the survey.
    raw = np.stack([(p[:,k]-delta[k]) @ rotation(roll[k]) for k in range(6)], axis=1)
    before = _stats(raw[test], _projection(x))
    signs = np.sign(np.arange(12)%6 - 2.5)
    axes = np.array([np.array(geom.layer_pose(i).rotation)[1:,0] for i in range(6)])
    direction = axes[None, :, :] * signs[tiles][..., None]
    trial = _transform(direction[training], np.zeros_like(delta), roll)
    # A sample confined to one side can constrain poses but not the bank gap.
    d = 0.
    if np.sum((_projection(pos) @ trial)**2)>50:
        d = _shape_fit(p[training], trial, _projection(pos))

    def candidate(outward):
        adjusted = raw + outward*direction
        xx, offsets, rolls = _refine(adjusted[training], pos, delta, roll)
        _check(np.all(np.diff(xx)>0) and np.max(abs(xx-x)) <= SEARCH_MM and
               np.max(abs(offsets)) <= SEARCH_MM and np.max(abs(rolls))<.1,
               "Refined pose outside survey range")
        stats = _stats(_transform(adjusted[test], offsets, rolls), _projection(xx))
        return xx, offsets, rolls, stats

    xx, offsets, rolls, base = candidate(0.)
    use_gap, after = False, base
    if abs(d)>.005:
        alternative = candidate(d)
        score = alternative[-1]
        if score["median_um"]<base["median_um"] and score["below_20_um"]>base["below_20_um"]:
            xx, offsets, rolls, after = alternative
            use_gap = True
            for i, tile in enumerate(cfg["tile_poses"]):
                tile["center_mm"][0] += float(signs[i]*d)
    improved = after["median_um"] < .95*before["median_um"]
    stable = before["median_um"] < 100 and after["median_um"] <= before["median_um"]+1.
    _check(after["median_um"] < 100 and (improved or stable),
           "Independent six-plane validation rejected the coarse geometry")
    cfg["layer_x_mm"] = xx.tolist()
    cfg["updates"] = [{str(i): dict(translation_mm=[0., *offsets[i].tolist()],
                                   rotation_vector_rad=[float(rolls[i]), 0., 0.]) for i in range(6)}]
    cfg = fit_air_envelope(cfg)
    centers = [t["center_mm"][0] for t in cfg["tile_poses"]]
    gaps = [1000*(centers[k+1]-centers[k]-geom.tile_size_mm[0]) for k in range(5)]
    return cfg, dict(split_tf=split, training_candidates=int(training.sum()), layer_fits=pairs,
                     survey_x_mm=x.tolist(), layer_x_mm=xx.tolist(), layer_deltas_mm=offsets.tolist(),
                     roll_rad=rolls.tolist(), central_applied=use_gap, trial_outward_um=d*1000, gaps_um=gaps,
                     holdout_before=before, holdout_layers=base, holdout_final=after)


def prepare(source, folder, nominal=NOMINAL, split=50000, original=None):
    """Write a separate survey, report and v0 for a new run. Never publish."""
    source, folder = Path(source), Path(folder)
    verify = _read(source/"verification.json")
    manifest = _read(source/"manifest.json")
    state = _read(source/"state.json")
    config = manifest["config"]
    survey = Path(nominal).read_bytes()
    geom = Geometry(json.loads(survey), pose="corrected")
    _check(verify["passed"] and verify["geometry_version"] == 0 and
           verify["run_id"] == source.name and state["state"] == "completed" and
           state["manifest_sha256"] == _digest(source/"manifest.json"),
           "Need a verified, completed v0 run")
    _check(config["unfolder"]["event_identification"] == "time" and
           config["unfolder"]["search_time_ns"] == WINDOW_NS and
           config["active_layers"] == list(range(6)) and config["clustering"] and
           manifest["daq_planes"] == geom.config["daq_planes"],
           "Need six time-selected MOSAIX planes with matching DAQ order and 50 us window")
    for name in ("geometry.json", "pixel_mask.json"):
        if name == "pixel_mask.json" and name not in manifest["sha256"]:
            _check(original is None and not (source/name).exists(), "Missing pixel mask provenance")
            continue
        _check(_digest(source/name) == manifest["sha256"][name], f"Modified source {name}")
    if original is not None:
        def inputs(run):
            log = (run.parents[1]/"replay.log").read_text()
            rows = json.loads(log[log.index("{"):])["sources"]
            _check(len(rows) == 6, "Need a six-plane MXCR receipt")
            return sorted((r["plane"], r["sha256"]) for r in rows)

        _check(config["run_number"] == 93 and inputs(source) == inputs(original) and
               _digest(original/"pixel_mask.json") == manifest["sha256"]["pixel_mask.json"] and
               _read(original.parents[1]/"planes.json") == _read(source.parents[1]/"planes.json"),
               "Source must match Run 93 inputs and pixel mask")
    events, count, digest = raw_sample(source/"children.jsonl", geom, config["run_number"])
    _check(count == verify["events"], "Incomplete child journal")
    cfg, report = fit(geom, events, split)
    report.update(schema="mosaix-cold-start-v1", source_id=source.name, run=config["run_number"],
                  nominal_sha256=hashlib.sha256(survey).hexdigest(), child_sha256=digest,
                  source_manifest_sha256=state["manifest_sha256"],
                  source_geometry_sha256=manifest["sha256"]["geometry.json"])
    if original is not None:
        report["geometry_sha256"] = _digest(original/"geometry.json")
    with (folder/"survey.json").open("xb") as stream:
        stream.write(survey)
    with (folder/"geometry.json").open("x") as stream:
        json.dump(cfg, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")
    report["v0_sha256"] = _digest(folder/"geometry.json")
    with (folder/"bootstrap.json").open("x") as stream:
        json.dump(report, stream, indent=2, allow_nan=False)
        stream.write("\n")
    return report


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Verified time-selected static run directory")
    parser.add_argument("nominal", type=Path, help="Rough six-plane survey with updates=[{}]")
    parser.add_argument("output", type=Path, help="New directory for the estimated geometry")
    parser.add_argument("--split", type=int, required=True, help="First validation parent TF ID")
    args = parser.parse_args()
    args.output.mkdir(parents=True)
    print(json.dumps(prepare(args.source, args.output, args.nominal, args.split), indent=2))

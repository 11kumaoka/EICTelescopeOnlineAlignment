"""Reproduce the Run 93 millimetre-scale perturbation study on saved RecHits."""
import argparse
import json
from pathlib import Path

import numpy as np

from calibration.alignment.mosaix_bootstrap import sample, fit
from calibration.alignment.mosaix_coarse import rotation
from geometry.mosaix import Geometry
from validation.replay_mosaix_run93 import source


def perturb(geom, events, shifts, angles):
    """Move the corrected v0 detector and its measurements together, in mm and radians."""
    cfg = geom.config
    pivots = np.array([geom.layer_pose(i).translation[1:] for i in range(6)])
    turns = np.array([rotation(a) for a in angles])
    offset = pivots+shifts-np.einsum("nij,nj->ni",turns,pivots)
    for k in range(6):
        old = cfg["updates"][0].setdefault(str(k),dict(translation_mm=[0.]*3,rotation_vector_rad=[0.]*3))
        old["translation_mm"][1:] = (pivots[k]+shifts[k]).tolist()
        old["rotation_vector_rad"][0] += float(angles[k])

    def transform(k, group):
        (a,b),(c,d) = turns[k]
        dy,dz = offset[k]
        return [(a*y+b*z+dy,c*y+d*z+dz,t,tile) for y,z,t,tile in group]

    rows = [(tf,[transform(k,g) for k,g in enumerate(layers)]) for tf,layers in events]
    return Geometry(cfg,pose="corrected"), rows


def study(directory):
    geom,events,digest = sample(directory,source())
    cases = [
        ("L2",np.eye(6)[2][:,None]*[1.,-1.],np.zeros(6)),
        ("L0",np.eye(6)[0][:,None]*[1.,0.],np.zeros(6)),
        ("L5",np.eye(6)[5][:,None]*[-1.,1.],np.zeros(6)),
        ("all",np.array([[1,0],[0,-1],[-1,1],[1,1],[0,-1],[-1,0]]),
         np.array([0.,.003,-.005,.005,.002,-.001]))]
    results = {}
    for name,shift,angle in cases:
        _,report = fit(*perturb(geom,events,shift,angle))
        results[name] = dict(shift_mm=shift.tolist(),roll_rad=angle.tolist(),report=report)
        before = report["holdout_before"]["median_um"]
        after = report["holdout_final"]["median_um"]
        print(f"{name}  median six-point RMS (µm)  {before:.2f} -> {after:.2f}",flush=True)
        if not report["layer_applied"] or after > 80 or after > .30*before:
            raise ValueError(f"Failed to recover the {name} perturbation")
    return dict(child_sha256=digest, cases=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prior",type=Path)
    parser.add_argument("--output",type=Path)
    args = parser.parse_args()
    result = study(args.prior)
    if args.output:
        with args.output.open("x") as out:
            json.dump(result,out,indent=2,allow_nan=False)
            out.write("\n")

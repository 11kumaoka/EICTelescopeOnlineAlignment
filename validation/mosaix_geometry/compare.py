"""Compare observed nominal and corrected tile frames and identities."""
import argparse
import json
import math
from pathlib import Path

from geometry.transforms import RigidTransform, axis_rotation, multiply, transpose
from validation.mosaix_geometry.fixture import ANGLE, SHIFT, TILT

# Module basis at phi0=phi_tilt=0. Local z is the beam direction.
MODULE = RigidTransform(((0, 0, 1), (-1, 0, 0), (0, -1, 0)), (250., 0., 0.),
                        child="module")
SHIFT_GLOBAL = (SHIFT[2], -SHIFT[0], -SHIFT[1])
ROTATION_GLOBAL = multiply(axis_rotation("x", ANGLE), axis_rotation("z", -TILT))


def close(actual, expected):
    for got, want in zip((*actual.translation, *sum(actual.rotation, ())),
                         (*expected.translation, *sum(expected.rotation, ()))):
        if not math.isclose(got, want, rel_tol=0, abs_tol=1e-8):
            raise ValueError(f"Transform mismatch for {actual.child}: {actual} vs {expected}")


def frame(tile):
    return RigidTransform(transpose([tile["column"], tile["row"], tile["normal"]]),
                          tile["center"], child=f"tile{tile['tile']}")


def compare(nominal, corrected):
    for report in (nominal, corrected):
        if not report["conversion_passed"] or len(report["tiles"]) != 12:
            raise ValueError("Both fixture poses must pass conversion")
    for tile, (before, after) in enumerate(zip(nominal["tiles"], corrected["tiles"])):
        if before["tile"] != tile or any(before[key] != after[key] for key in ("tile", "volume_id", "cell_ids")):
            raise ValueError(f"Tile {tile} identity changed")
        local = RigidTransform(axis_rotation("z", math.pi * (tile % 2)),
                               ((tile % 6 - 2.5) * 4.5, (tile // 6 - 0.5) * 11, 0),
                               parent="module", child=f"tile{tile}")
        close(frame(before), MODULE @ local)
        close(frame(after), frame(before).updated(ROTATION_GLOBAL, SHIFT_GLOBAL,
                                                  pivot=MODULE.translation))
        close(frame(corrected["tiles"][0]).inverse() @ frame(after),
              frame(nominal["tiles"][0]).inverse() @ frame(before))
    print("12 rigid tile poses and invariant VolumeID/sample CellID sets verified")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("nominal", type=Path)
    parser.add_argument("corrected", type=Path)
    args = parser.parse_args()
    compare(json.loads(args.nominal.read_text()), json.loads(args.corrected.read_text()))

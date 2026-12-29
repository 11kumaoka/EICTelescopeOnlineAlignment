"""Size the DD4hep Air envelopes around the cold-start MOSAIX sensor poses."""
from copy import deepcopy
from math import cos, hypot, sin

from geometry.mosaix import Geometry
from geometry.mosaix.model import TOLERANCE, half_extent, layer_frame, module_placement, nominal_tiles


def _contain(existing, required):
    # Retain any already-valid dimension. Leave one micrometre at a new boundary.
    return existing if existing >= required + TOLERANCE else required + .001


def fit_air_envelope(config):
    """Return a copy sized for one initial correction, without moving silicon.

    layer_x_mm locates the Air modules along the beam. Global Y and Z offsets
    are bounded separately at 50 mm. DD4hep uses one common module size and
    one pair of Tube margins for all layers, including passive Plane 05.
    """
    result = deepcopy(config)
    if result.get("updates", []) == []:
        result["updates"] = [{}]
    geom = Geometry(result, pose="corrected")
    if len(result["updates"]) != 1:
        raise ValueError("Expected a single initial MOSAIX pose")
    cfg = geom.config
    radii = list(cfg["layer_x_mm"])
    frames = [geom.layer_pose(i) for i in range(len(radii))]
    if "passive_plane05_x_mm" in cfg:
        radius = cfg["passive_plane05_x_mm"]
        frames.append(layer_frame(radius, len(radii)))
        radii.append(radius)

    # Mirror the compact renderer, including its tiny Air-module tilt for
    # rotations that DD4hep might otherwise discard near the identity.
    extents = [0., 0., 0.]
    tile_half = [v / 2 for v in geom.tile_size_mm]
    tilts = []
    for i, (radius, frame) in enumerate(zip(radii, frames)):
        if max(map(abs, frame.translation[1:])) > 50.:
            raise ValueError("MOSAIX transverse offset exceeds 50 mm")
        tilt, components = module_placement(radius, i, frame, nominal_tiles(i, cfg))
        tilts.append(abs(tilt))
        for tile in components:
            half = half_extent(tile.rotation, tile_half)
            for axis in range(3):
                extents[axis] = max(extents[axis], abs(tile.translation[axis]) + half[axis])
    width, length, depth = [_contain(v / 2, e) for v, e in zip(cfg["module_size_mm"], extents)]
    result["module_size_mm"] = [2 * width, 2 * length, 2 * depth]
    result["tube_length_mm"] = 2 * _contain(cfg["tube_length_mm"] / 2, length)

    # A large transverse shift increases the outer radius even at fixed X.
    inner = outer = 0.
    for radius, tilt in zip(radii, tilts):
        radial = depth * cos(tilt) + width * sin(tilt)
        transverse = width * cos(tilt) + depth * sin(tilt)
        inner = max(inner, radial)
        outer = max(outer, hypot(radius + radial, transverse) - radius)
    result["tube_radial_margins_mm"] = [
        _contain(v, e) for v, e in zip(cfg["tube_radial_margins_mm"], (inner, outer))
    ]
    # Fail closed on overlapping tubes, out-of-order layers, invalid world
    # dimensions, or any other violation of the existing placement contract.
    Geometry(result, pose="corrected").compact(acts_metadata=True)
    return result

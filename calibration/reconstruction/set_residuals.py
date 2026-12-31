"""Compact final residual histograms shared by the replay and the monitor."""
import math

from geometry.mosaix import LAYERS, MIN_LAYERS, MAX_LAYERS

HIST_BINS = 400
HIST_LIMIT_UM = 100.


def _valid_histogram(hist):
    if not isinstance(hist, dict) or hist.keys() != {"count", "sum", "sum_squares", "bins"}:
        return False
    n, total, squares, bins = (hist[k] for k in ("count", "sum", "sum_squares", "bins"))
    if (type(n) is not int or n < 0 or not isinstance(bins, list) or len(bins) != HIST_BINS+2
            or any(type(v) is not int or v < 0 for v in bins) or sum(bins) != n
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in (total, squares))):
        return False
    if not n:
        return total == squares == 0.
    return squares >= 0. and total**2 <= n * squares * (1. + 1.e-9)


def valid_residuals(data, layer_count=LAYERS):
    """Reject truncated, mismatched or non-finite layers, including flow bins."""
    if (type(layer_count) is not int or not MIN_LAYERS <= layer_count <= MAX_LAYERS
            or not isinstance(data, dict) or data.keys() != {"x", "y"}):
        return False
    try:
        return (all(isinstance(axis, list) and len(axis) == layer_count and all(map(_valid_histogram, axis))
                    for axis in data.values())
                and all(x["count"] == y["count"] for x, y in zip(data["x"], data["y"])))
    except OverflowError:
        return False

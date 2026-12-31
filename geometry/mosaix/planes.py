"""DAQ labels in beam order. CellIDs and MXTF always use the index in this list."""
import argparse
import json
from pathlib import Path

from .cellid import MAX_LAYERS, MIN_LAYERS

PLANE06 = (0, 1, 2, 6, 3, 4)


def plane_order(values, *, count=None):
    if (not isinstance(values, (list, tuple)) or not MIN_LAYERS <= len(values) <= MAX_LAYERS
            or (count is not None and len(values) != count)
            or any(type(i) is not int or not 0 <= i <= 255 for i in values)
            or len(set(values)) != len(values)):
        raise ValueError("Expected one distinct DAQ plane number per geometry layer in beam order")
    return tuple(values)


def add_flip_arguments(parser):
    parser.add_argument('--flip-layer-x', dest='flip_layers_x', action='append',
                        type=int, choices=range(MAX_LAYERS), metavar='LAYER',
                        help='Flip monitoring X for a zero-based geometry layer (repeatable)')
    parser.add_argument('--flip-tile-row-layer', dest='flip_tile_row_layers', action='append',
                        type=int, choices=range(MAX_LAYERS), metavar='LAYER',
                        help='Reverse rows within each tile of a zero-based geometry layer (repeatable)')


def inserted(x_mm, *, flip_layers_x=None, flip_tile_row_layers=None):
    from .model import Geometry, load_config
    config = load_config()
    x = config['layer_x_mm']
    config.update(passive_plane05_x_mm=x[5], daq_planes=list(PLANE06), layer_x_mm=x[:3] + [x_mm] + x[3:5])
    if flip_layers_x is not None:
        config["flip_layers_x"] = flip_layers_x
    if flip_tile_row_layers is not None:
        config["flip_tile_row_layers"] = flip_tile_row_layers
    Geometry(config).compact(acts_metadata=True)
    return config


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plane06-x-mm', required=True, type=float)
    add_flip_arguments(parser)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    config = inserted(args.plane06_x_mm, flip_layers_x=args.flip_layers_x,
                      flip_tile_row_layers=args.flip_tile_row_layers)
    with args.output.open('x') as out:
        print(json.dumps(config, indent=2), file=out)

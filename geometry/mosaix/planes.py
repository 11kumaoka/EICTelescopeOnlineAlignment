"""DAQ labels in beam order. CellIDs and MXTF always use the index in this list."""
import argparse
import json
from pathlib import Path

PLANE06 = (0, 1, 2, 6, 3, 4)


def plane_order(values):
    if (not isinstance(values, (list, tuple)) or len(values) != 6
            or any(type(i) is not int or not 0 <= i <= 255 for i in values)
            or len(set(values)) != 6):
        raise ValueError("Expected six distinct DAQ plane numbers in beam order")
    return tuple(values)


def inserted(x_mm, *, flip_plane06_x=False):
    from .model import Geometry, load_config
    config = load_config()
    x = config['layer_x_mm']
    config.update(passive_plane05_x_mm=x[5], daq_planes=list(PLANE06), layer_x_mm=x[:3] + [x_mm] + x[3:5])
    if flip_plane06_x:
        config["flip_plane06_x"] = True
    Geometry(config).compact(acts_metadata=True)
    return config


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plane06-x-mm', required=True, type=float)
    parser.add_argument('--flip-plane06-x', action='store_true',
                        help='Reverse transverse X of the entire Plane 06 in reconstruction')
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    config = inserted(args.plane06_x_mm, flip_plane06_x=args.flip_plane06_x)
    with args.output.open('x') as out:
        print(json.dumps(config, indent=2), file=out)

"""Generate the six-plane development MOSAIX DD4hep compact XML."""
import argparse
from pathlib import Path

from . import DEFAULT_CONFIG, Geometry, load_config
from .planes import add_flip_arguments


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new compact XML path")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--pose", default="nominal")
    parser.add_argument("--acts-metadata", action="store_true")
    add_flip_arguments(parser)
    args = parser.parse_args()
    config = load_config(args.config)
    if args.flip_layers_x:
        config.setdefault("flip_layers_x", []).extend(args.flip_layers_x)
    if args.flip_tile_row_layers:
        config.setdefault("flip_tile_row_layers", []).extend(args.flip_tile_row_layers)
    Geometry(config, pose=args.pose).write_xml(args.output, acts_metadata=args.acts_metadata)


if __name__ == "__main__":
    main()

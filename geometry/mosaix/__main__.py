"""Generate the six-plane development MOSAIX DD4hep compact XML."""
import argparse
from pathlib import Path

from . import DEFAULT_CONFIG, Geometry, load_config


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new compact XML path")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--pose", default="nominal")
    parser.add_argument("--acts-metadata", action="store_true")
    args = parser.parse_args()
    Geometry(load_config(args.config), pose=args.pose).write_xml(args.output, acts_metadata=args.acts_metadata)


if __name__ == "__main__":
    main()

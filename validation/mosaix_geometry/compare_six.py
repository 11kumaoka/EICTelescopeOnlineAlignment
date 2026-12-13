"""Verify 72 actual tile poses and stable IDs across three independent loads."""
import argparse
import json
from pathlib import Path

from validation.mosaix_geometry import cellid_six
from validation.mosaix_geometry.compare import close, frame
from validation.mosaix_geometry.fixture_six import POSES


def compare(reports, manifest):
    nominal_frames = {}
    for name in POSES:
        report = reports[name]
        expected = manifest["expected_tiles"][name]
        tiles = report["tiles"]
        if not report["conversion_passed"] or len(tiles) != 72 or len(expected) != 72:
            raise ValueError(f"{name}: 72 observed and expected tiles required")
        keys = [(tile["layer"], tile["tile"]) for tile in tiles]
        expected_keys = [(layer, tile) for layer in range(6) for tile in range(12)]
        if keys != expected_keys:
            raise ValueError(f"{name}: rows must contain all 72 (layer, tile) keys in order")
        for field in ("volume_id", "geometry_id"):
            ids = [tile[field] for tile in tiles]
            if any(type(value) is not int or value <= 0 for value in ids) or len(set(ids)) != 72:
                raise ValueError(f"{name}: {field} must contain 72 unique positive IDs")

        anchors = {}
        for measured, target in zip(tiles, expected):
            layer, tile = measured["layer"], measured["tile"]
            if (layer, tile) != (target["layer"], target["tile"]):
                raise ValueError(f"{name}: fixture and measured tile keys differ")
            volume = cellid_six.encode(layer, tile, 0, 0)
            sample = [cellid_six.encode(layer, tile, column, row)
                      for column in (0, 78, 155) for row in (0, 222, 443)]
            if measured["volume_id"] != volume or measured["cell_ids"] != sample:
                raise ValueError(f"{name}: VolumeID or sampled CellIDs changed for L{layer}T{tile}")
            observed = frame(measured)
            close(observed, frame(target))
            if tile == 0:
                anchors[layer] = observed.inverse()
            # Express each pose in Tile 0 of the same layer.
            relative = anchors[layer] @ observed
            if name == "nominal":
                nominal_frames[(layer, tile)] = relative
            else:
                close(relative, nominal_frames[(layer, tile)])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("result", type=Path)
    args = parser.parse_args()
    manifest = json.loads((args.result / "manifest.json").read_text())
    reports = {name: json.loads((args.result / f"{name}.json").read_text()) for name in POSES}
    compare(reports, manifest)
    print("72 actual tile frames, layer-relative transforms and ID sets verified over three loads")

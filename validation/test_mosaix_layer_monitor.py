"""Check monitor layer inventories without requiring ROOT or a live receiver."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from calibration.reconstruction.mosaix_snapshot import compare_snapshot
from geometry.mosaix import Geometry, TILES, encode, load_config
from mosaixReplayer.subtf_windows import record
from visualization.mosaix import (archive, event_monitor, geometry_monitor, map_deltas,
                                  server, set_monitor, tracking_monitor)


EXAMPLES = Path(__file__).resolve().parents[1] / "configs/examples"
COUNTS = range(4, 8)
REFERENCE = 1  # Interior reference maximizes the number of selectable pairs.


def geometry(count):
    config = json.loads((EXAMPLES / f"layers{count}.json").read_text())
    return load_config(EXAMPLES / config["geometry"])


def map_keys(count):
    pairs = [f"ref{REFERENCE}_l{i}" for i in range(count) if i != REFERENCE]
    pairs.extend(f"adj{i}_l{i+1}" for i in range(count-1))
    pairs.extend(f"pair{i}_l{j}" for i in range(count) for j in range(i+2, count)
                 if REFERENCE not in (i, j))
    return [f"hit_xy_l{i}" for i in range(count)] + [
        f"corr_{axis}{tag}_{pair}" for pair in pairs for axis in "xy" for tag in ("", "_w0", "_w1", "_w2")]


def snapshot(count):
    names = map_keys(count) + ["timeframes", "layer_quality", "pixel_mask_counts", "track_chi2",
                               "track_chi2_ndf", "track_ndf", "track_measurements", "tracks_per_event"]
    names.extend(f"residual_{axis}_l{i}" for axis in "xy" for i in range(count))
    names.extend(f"delta_{kind}_ref{REFERENCE}_l{i}" for kind in ("window", "time")
                 for i in range(count) if i != REFERENCE)
    entries = dict.fromkeys(names, 0)
    entries["raw_hits_per_tf"] = 1
    entries.update({f"raw_hits_per_tf_l{i}": 1 for i in range(count)})
    meta = dict(reference_layer=REFERENCE, entries=entries, timeframes=1, track_summary={})
    if count != 6:  # Legacy six-plane snapshots omit these fields.
        meta.update(layer_count=count, active_layer_mask=(1 << count) - 1)
    return meta


def compare(meta):
    # Stub the ROOT methods used by compare_snapshot for empty and one-entry histograms.
    objects = {}
    for number in (0, 1):
        hist = Mock()
        hist.GetEntries.return_value = number
        hist.ClassName.return_value = "TH1D"
        hist.GetNcells.return_value = 1
        hist.GetArray.return_value = bytes([number])
        objects.update({name: hist for name, n in meta["entries"].items() if n == number})
    for name, value in (("snapshot_metadata", meta), ("track_summary", meta["track_summary"])):
        objects[name] = Mock()
        objects[name].GetString.return_value = json.dumps(value)
    source = Mock()
    source.Get.side_effect = objects.__getitem__
    return dict(compare_snapshot(source, source, meta))


class LayerMonitorTest(unittest.TestCase):
    def test_snapshot_inventory(self):
        for count in COUNTS:
            with self.subTest(count=count):
                meta = snapshot(count)
                self.assertEqual(compare(meta).keys(), meta["entries"].keys())
                if count > 4:
                    meta["active_layer_mask"] = ((1 << count) - 1) ^ (1 << 2)
                    with self.assertRaisesRegex(ValueError, "Invalid layer raw hit"):
                        compare(meta)
                    meta["entries"]["raw_hits_per_tf_l2"] = 0
                    self.assertEqual(compare(meta).keys(), meta["entries"].keys())
                del meta["entries"][f"corr_y_w2_pair0_l{count-1}"]
                with self.assertRaisesRegex(ValueError, "Incomplete selectable"):
                    compare(meta)

    def test_live_map_capacity_and_layer_ids(self):
        route = "/map-delta?base=1&after=1&end=2&maps="
        self.assertEqual(len(map_keys(7)), 191)
        for count in COUNTS:
            with self.subTest(count=count), TemporaryDirectory() as folder:
                root = Path(folder)
                empty = [0, 0, 0, [0] * 7]
                maps = dict.fromkeys(map_keys(count), empty)
                header = dict(snapshot_id=2, map_base=1, run_id="test", maps=maps)
                path = root / "live_000002.bins"
                path.write_text(json.dumps(header) + "\n")
                for selection in ("all", ",".join(maps)):
                    self.assertEqual(json.loads(map_deltas.delta_response(root, route + selection)), header)
                for name in ("hit_xy_l7", "corr_x_w2_pair0_l7"):
                    with self.assertRaises(ValueError):
                        map_deltas.delta_response(root, route + name)
                    path.write_text(json.dumps(dict(header, maps={name: empty})) + "\n")
                    with self.assertRaises(ValueError):
                        map_deltas.delta_response(root, route + "all")

    def test_archived_window_history(self):
        for count in COUNTS:
            with self.subTest(count=count), TemporaryDirectory() as folder:
                root = Path(folder)
                (root / "snapshots").mkdir()
                (root / "builder").mkdir()
                meta = dict(snapshot(count), run_id=root.name, snapshot_id=1, file="snapshot_000001.root")
                (root / "snapshots/latest.json").write_text(json.dumps(meta))
                (root / "snapshots" / meta["file"]).write_bytes(b"root")
                frame = dict(index=0, calibration_id=1, partial=False,
                             coverage=[dict(layer=i, begin=0, end=i+1) for i in range(count)])
                row = record(dict(schema="mosaix-hit-tf-audit-v1", frame=frame), range(count), 42, root.name)
                path = root / "builder/subtf-windows.jsonl"
                path.write_text(json.dumps(row) + "\n")
                _, payload = archive.collect(root)
                windows = json.loads(payload["/subtf.json"])
                self.assertEqual(windows["history"], [[0, list(range(1, count+1))]])
                self.assertEqual(windows["unknown"], [0] * count)
                path.write_text(json.dumps(dict(row, active_layer_mask=1 << count)) + "\n")
                with self.assertRaises(ValueError):
                    server.WindowMonitor(path, layer_count=count).snapshot()

    def test_geometry_display_bounds_and_mask(self):
        for count in COUNTS:
            with self.subTest(count=count), TemporaryDirectory() as folder:
                root = Path(folder)
                config = geometry(count)
                (root / "geometry.json").write_text(json.dumps(config))
                bounds = server.sensor_bounds(root)
                tiles, planes = event_monitor.detector(root, Geometry(config), 0)
                self.assertEqual(len(planes), count)
                self.assertEqual([len(row) for row in tiles], [TILES] * count)
                expected = [[[p[k][0][0], p[k][-1][1]] for k in ("ySpans", "spans")] for p in planes]
                self.assertEqual(bounds, expected)
                for plane, x in zip(planes, config["layer_x_mm"]):
                    self.assertAlmostEqual(plane["x"], x)
                (root / "children.jsonl").touch()
                (root / "tracks.jsonl").touch()
                (root / "display-offsets.json").write_text("[]")
                spec = dict(sourceRunID="run", trackSetID=1, ckfChi2Cut=10000)
                display = event_monitor.verified_display(root, dict(config, updates=[{}]), spec)
                self.assertEqual(display["planes"]["1"], planes)
                pixel = dict(layer=count-1, tile=11, column=155, row=443)
                mask = dict(session="s", revision=1, pixels=[pixel])
                server.validate_mask(mask, count)
                pixel["layer"] = count
                with self.assertRaises(ValueError):
                    server.validate_mask(mask, count)

    def test_surface_history(self):
        for count in COUNTS:
            with self.subTest(count=count), TemporaryDirectory() as folder:
                root = Path(folder)
                model = Geometry(geometry(count))
                tiles, planes = event_monitor.detector(root, model, 0)
                positions = []
                for layer, row in enumerate(tiles):
                    for tile, pose in enumerate(row):
                        matrix = [[*r, t] for r, t in zip(pose.rotation, pose.translation)] + [[0, 0, 0, 1]]
                        positions.append(dict(layer=layer, tile=tile, volume=encode(layer, tile, 0, 0),
                                              transform=matrix))
                (root / "mille").mkdir()
                (root / "mailbox").mkdir()
                state = dict(run_id="test", run_number=1, identity={}, version=0, snapshot_sha256="a")
                (root / "mailbox/v0.json").write_text(json.dumps(state))
                surfaces = dict(positions=positions, snapshot_sha256="a")
                (root / "mille/v0.surfaces.json").write_text(json.dumps(surfaces))
                self.assertEqual(event_monitor.detector(root, model, 0)[1], planes)
                baseline = geometry_monitor.history(root)["updates"][0]
                self.assertEqual(baseline["cumulative"], [[0.] * 6] * count)
                self.assertEqual(baseline["applied"], [None] * count)

    def test_track_and_set_monitors(self):
        for count in COUNTS:
            with self.subTest(count=count), TemporaryDirectory() as folder:
                root = Path(folder)
                (root / "geometry.json").write_text(json.dumps(geometry(count)))
                child = dict(tfID=1, eventID=0, alignmentVersion=0, hits=[dict(layer=count-1)],
                             recHits=[dict(positionMM=[0, 0, 0])])
                track = dict(hitIndices=[0], positionMM=[0, 0, 0], momentumGeV=[1, 0, 0], measurementChi2=[1])
                fit = dict(tfID=1, eventID=0, resolvedTracks=[track], alignmentDecisions=["accepted"])
                (root / "children.jsonl").write_text(json.dumps(child) + "\n")
                (root / "tracks.jsonl").write_text(json.dumps(fit) + "\n")
                layers = tracking_monitor.tracking_monitor(root)["versions"][0]["layers"]
                self.assertEqual([layer["used"]["n"] for layer in layers], [0] * (count-1) + [1])
                step = dict(iteration=0, delta=[[0.] * 6] * count, proposal=[[1., 0, 0, 0, 0, 0]] * count,
                            layer_chi2=[1] * count)
                summary = dict(schema=set_monitor.SCHEMA, run_id="run", layer_count=count,
                               sets=[dict(set_id=0, initial_id="v0-0", history=[step])])
                (root / "set_alignment").mkdir()
                (root / "set_alignment/progress.json").write_text(json.dumps(summary))
                result = set_monitor.set_monitor([root])["runs"][0]["sets"][0]["history"][0]
                self.assertEqual(result["run_proposal"], step["proposal"])


if __name__ == "__main__":
    unittest.main()

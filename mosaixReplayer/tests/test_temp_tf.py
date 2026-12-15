import json
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Thread
import time
import unittest

from mosaixReplayer.mxcr import read_header, records
from mosaixReplayer.mxcr_export import PROFILE, SYNC_SCHEMA, data_record, digest, header
from mosaixReplayer.online_tf import OnlineTFBuilder
from mosaixReplayer.online_tf_zmq import _validate_frame, receive_frames, run_builder, send_input
from mosaixReplayer.online_replay import replay
from mosaixReplayer.opaque_replay import SOURCES
from mosaixReplayer.temp_tf import BOARD, build_mxcr_temp_tf, build_temp_tf, json_observations
from mosaixReplayer.temp_tf_zmq import receive_session, send_session
from mosaixReplayer.tests import test_mosaix_window_replay as fixture
from mosaixReplayer.tests.test_opaque_replay import available_ports


class TempTFTest(unittest.TestCase):
    def build_fixture(self, root, with_hits):
        root.mkdir(parents=True, exist_ok=True)
        _, export = fixture.MosaixWindowReplayTest().run_fixture(root, with_hits)
        manifest = json.loads((export / "manifest.json").read_text())
        return list(json_observations(export / "observed")), manifest["acquisition"]

    def make_mxcr_export(self, export, observations, acquisition):
        export.mkdir()
        profile = dict(info_high=1, field=1, flags=0, sequence_modulus=256)
        entries = []
        sidecar = []
        for layer in range(6):
            source = f"layer{layer}"
            chip = f"chip{layer}"
            path = export / f"{source}.mxcr"
            ordinal = 0
            layer_rows = [row for row in observations if row["source_id"] == source]
            boundaries = [row for row in layer_rows if row["kind"] == "sync_boundary"]
            links = {}
            with path.open("wb") as stream:
                stream.write(header({"source": {"chip_index": layer, "chip_name": chip}}))
                for start, end in zip(boundaries, boundaries[1:]):
                    for tile in range(12):
                        hits = sorted((row for row in layer_rows if row["kind"] == "pixel_data"
                                       and row["tile"] == tile
                                       and row["local_sync_count"] == start["local_sync_count"]
                                       and row["clock_counter"] == end["clock_counter"]),
                                      key=lambda row: (row["pixel_x"], row["pixel_z"]))
                        stream.write(data_record(tile, start["local_sync_count"], ordinal,
                                                 [(row["pixel_x"], row["pixel_z"]) for row in hits], profile))
                        for pixel, row in enumerate(hits):
                            links[row["sequence"]] = (ordinal, pixel)
                        ordinal += 1
                for observation in layer_rows:
                    row = observation.copy()
                    if row["kind"] == "pixel_data":
                        for key in ("tile", "pixel_x", "pixel_z"):
                            row.pop(key)
                        packet, pixel = links[row["sequence"]]
                        row.update(packet=packet, pixel=pixel)
                    sidecar.append(row)
            entries.append({"layer": layer, "chip": chip, "file": path.name, "sha256": digest(path)})
        sidecar.extend(row for row in observations if row["source_id"] == BOARD)
        sync_path = export / "sync-observations.jsonl"
        sync_path.write_text("".join(json.dumps(row) + "\n" for row in sidecar))
        manifest = {
            "schema": PROFILE, "sources": entries,
            "sync": {"schema": SYNC_SCHEMA, "file": sync_path.name, "sha256": digest(sync_path),
                     "acquisition": acquisition,
                     "logical_tile_to_gta": {f"layer{i}": list(range(12)) for i in range(6)}},
        }
        (export / "manifest.json").write_text(json.dumps(manifest))
        return sync_path

    def test_hits_windows_and_missed_marker(self):
        with TemporaryDirectory() as temp:
            observations, acquisition = self.build_fixture(Path(temp), True)
            document = build_temp_tf(observations, acquisition)
            frames = document["frames"]
            self.assertEqual(len(frames), 3)
            self.assertEqual([frame["board_start_tick"] for frame in frames], [0, 10_000_000, 20_000_000])
            windows = [window for frame in frames for window in frame["layers"]["layer0"]["windows"]]
            self.assertEqual([(hit["tile"], hit["signal"]) for w in windows for hit in w["hits"]],
                             [(0, 600), (0, 800), (11, 800), (0, 700)])
            self.assertTrue(any(w["board_start_tick"][0] < 10_000_000 < w["board_end_tick"][0]
                                for w in windows if w["board_end_tick"]))
            self.assertFalse(any(frame["has_late_data"] for frame in frames))
            self.assertIn("missing_periodic_marker", frames[1]["layers"]["layer2"]["issues"])
            self.assertEqual(frames[2]["layers"]["layer2"]["end_marker"]["local_trigger_count"], 3)

    def test_empty_missing_late_and_zmq_roundtrip(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            empty, acquisition = self.build_fixture(root / "empty", False)
            frames = build_temp_tf(empty, acquisition)["frames"]
            self.assertEqual(frames[0]["occupancy"], "empty")
            self.assertEqual(frames[1]["occupancy"], "unknown")

            (root / "data").mkdir()
            rows, acquisition = self.build_fixture(root / "data", True)
            layer = [row for row in rows if row["source_id"] == "layer0"]
            hit = next(row for row in layer if row["kind"] == "pixel_data")
            layer.remove(hit)
            layer.append(hit)
            layer = [row | {"sequence": index} for index, row in enumerate(layer)]
            rows = layer + [row for row in rows if row["source_id"] not in {"layer0", "layer1"}]
            document = build_temp_tf(rows, acquisition)
            frame = document["frames"][0]
            self.assertTrue(frame["has_late_data"])
            self.assertEqual(frame["layers"]["layer1"]["issues"], ["no_observations"])
            self.assertEqual(frame["occupancy"], "nonempty")
            self.assertEqual(frame["completeness"], "incomplete")
            self.assertIn(hit["clock_counter"], [h["clock_counter"]
                          for w in frame["layers"]["layer0"]["windows"] for h in w["late_hits"]])

            output = root / "received.json"
            endpoint = f"tcp://127.0.0.1:{available_ports()}"
            results = Queue()

            def receive():
                try:
                    results.put(receive_session(endpoint, output, 3000))
                except Exception as error:
                    results.put(error)

            worker = Thread(target=receive)
            worker.start()
            try:
                sha = send_session(document, endpoint, 3000)
            finally:
                worker.join(5)
            self.assertFalse(worker.is_alive())
            self.assertEqual(results.get_nowait(), (document, sha))
            self.assertEqual(json.loads(output.read_text()), document)

    def test_startup_loss_and_clock_wrap(self):
        with TemporaryDirectory() as temp:
            rows, acquisition = self.build_fixture(Path(temp), False)
            for row in rows:
                row["clock_counter"] = (row["clock_counter"] - 1) % 2**32
            rows = [row for row in rows
                    if not (row["source_id"] == "layer1" and row["kind"] == "periodic_trigger"
                            and row["local_trigger_count"] == 1)]
            document = build_temp_tf(rows, acquisition)
            first = document["frames"][0]
            self.assertEqual(first["board"]["start"]["clock_counter"], 2**32 - 1)
            self.assertEqual(first["board"]["end"]["source_id"], BOARD)
            self.assertEqual(first["board_end_tick"], 10_000_000)
            self.assertEqual(first["layers"]["layer1"]["issues"], ["missing_startup_anchor"])
            self.assertTrue(document["unassigned"]["layer1"])

    def test_board_physics_uses_half_open_interval(self):
        with TemporaryDirectory() as temp:
            rows, acquisition = self.build_fixture(Path(temp), False)
            board = [row for row in rows if row["source_id"] == BOARD]
            physics = {key: board[1][key] for key in ("source_id", "schema", "clock_counter")}
            physics.update(kind="physics_trigger", physics_count=1, pattern=5)
            board.insert(2, physics)
            rows = [row for row in rows if row["source_id"] != BOARD]
            rows.extend(row | {"sequence": index} for index, row in enumerate(board))
            frames = build_temp_tf(rows, acquisition)["frames"]
            self.assertEqual(frames[0]["board"]["physics_triggers"], [])
            self.assertEqual(frames[1]["board"]["physics_triggers"], [physics | {"sequence": 2}])
            self.assertEqual(frames[1]["occupancy"], "nonempty")

    def test_build_from_mxcr_and_sidecar(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            observations, acquisition = self.build_fixture(root / "observations", True)
            export = root / "mxcr"
            sync_path = self.make_mxcr_export(export, observations, acquisition)
            self.assertEqual(build_mxcr_temp_tf(export), build_temp_tf(observations, acquisition))
            sync_path.write_text(sync_path.read_text() + "{}\n")
            with self.assertRaisesRegex(ValueError, "sidecar digest mismatch"):
                build_mxcr_temp_tf(export)

    def test_online_watermark_and_timeout_do_not_republish(self):
        with TemporaryDirectory() as temp:
            rows, acquisition = self.build_fixture(Path(temp), True)
            builder = OnlineTFBuilder(acquisition, timeout_ms=100)
            self.addCleanup(builder.close)
            board_markers = 0
            for row in rows:
                if row["source_id"] != "layer0":
                    if row["source_id"] == BOARD and row["kind"] == "periodic_trigger":
                        board_markers += 1
                    builder.observation(row, 100 if row["source_id"] == BOARD and board_markers > 2 else 10)
            for source in SOURCES:
                if source != "layer0":
                    builder.watermark(source, 0)
            self.assertEqual(builder.ready(109), [])
            frames = builder.ready(110)
            self.assertEqual(len(frames), 1)
            self.assertEqual(frames[0]["publication"],
                             {"reason": "timeout", "missing_watermarks": ["layer0"],
                              "unresolved_layers": ["layer0"]})
            self.assertEqual(frames[0]["completeness"], "incomplete")
            for row in rows:
                if row["source_id"] == "layer0":
                    builder.observation(row, 120)
            builder.watermark("layer0", 0)
            self.assertEqual(builder.ready(120), [])
            audit = builder.finish()
            self.assertTrue(any(event["kind"] == "late_hit" and event["frame"] == 0
                                for event in audit))
            self.assertEqual(builder.published_count, 1)

    def test_online_watermarks_publish_before_eos(self):
        with TemporaryDirectory() as temp:
            rows, acquisition = self.build_fixture(Path(temp), True)
            builder = OnlineTFBuilder(acquisition, timeout_ms=1000)
            self.addCleanup(builder.close)
            for row in rows:
                builder.observation(row, 0)
            for source in SOURCES[:-1]:
                builder.watermark(source, 0)
            self.assertEqual(builder.ready(10), [])
            builder.watermark(BOARD, 0)
            frames = builder.ready(10)
            self.assertEqual(len(frames), 1)
            self.assertEqual(frames[0]["publication"]["reason"], "watermark")
            expected = build_temp_tf(rows, acquisition)["frames"][0]
            self.assertEqual({key: value for key, value in frames[0].items() if key != "publication"}, expected)
            self.assertEqual(builder.ready(10), [])

    def test_online_mxcr_zmq_publishes_before_input_end(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            rows, acquisition = self.build_fixture(root / "fixture", True)
            sync = {"schema": SYNC_SCHEMA, "acquisition": acquisition,
                    "logical_tile_to_gta": {f"layer{i}": list(range(12)) for i in range(6)}}
            chips = {f"layer{i}": f"chip{i}" for i in range(6)}
            by_source = {source: [row for row in rows if row["source_id"] == source] for source in SOURCES}
            output = root / "frames.jsonl"
            port = available_ports()
            input_endpoint = f"tcp://127.0.0.1:{port}"
            output_endpoint = f"tcp://127.0.0.1:{port + 1}"
            results = Queue()

            def execute(function, *args, **kwargs):
                try:
                    results.put(function(*args, **kwargs))
                except Exception as error:
                    results.put(error)

            receiver = Thread(target=execute, args=(receive_frames, output_endpoint, output, 5000))
            builder = Thread(target=execute, args=(run_builder, input_endpoint, output_endpoint, root / "builder"),
                             kwargs={"timeout_ms": 4000, "io_timeout_ms": 5000})
            receiver.start()
            builder.start()
            profile = dict(info_high=1, field=1, flags=0, sequence_modulus=256)
            ordinals = dict.fromkeys(SOURCES[:-1], 0)

            def encode(row):
                source = row["source_id"]
                row = row.copy()
                if row["kind"] == "pixel_data":
                    tile, x, z = (row.pop(key) for key in ("tile", "pixel_x", "pixel_z"))
                    ordinal = ordinals[source]
                    ordinals[source] += 1
                    raw = data_record(tile, row["local_sync_count"], ordinal, [(x, z)], profile)
                    yield "mxcr", source, raw[:11]
                    yield "mxcr", source, raw[11:]
                    row.update(packet=ordinal, pixel=0)
                yield "sync", source, json.dumps(row).encode()

            def events():
                for layer, source in enumerate(SOURCES[:-1]):
                    data = header({"source": {"chip_index": layer, "chip_name": chips[source]}})
                    yield "mxcr", source, data
                for source in SOURCES:
                    pending = by_source[source][:-1] if source == "layer1" else by_source[source]
                    for row in pending:
                        yield from encode(row)
                for source in SOURCES:
                    yield "watermark", source, b'{"frame":0}'
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    if output.exists() and output.stat().st_size:
                        break
                    time.sleep(0.01)
                else:
                    raise AssertionError("TF was not received before remaining input")
                yield from encode(by_source["layer1"][-1])

            try:
                send_input(sync, chips, events(), input_endpoint, timeout_ms=5000)
            finally:
                builder.join(8)
                receiver.join(8)
            self.assertFalse(builder.is_alive())
            self.assertFalse(receiver.is_alive())
            outcomes = [results.get_nowait(), results.get_nowait()]
            self.assertTrue(all(not isinstance(item, Exception) for item in outcomes), outcomes)
            frames = [json.loads(line) for line in output.read_text().splitlines()]
            self.assertEqual(len(frames), 3)
            expected = build_temp_tf(rows, acquisition)["frames"][0]
            self.assertEqual({key: value for key, value in frames[0].items() if key != "publication"}, expected)
            self.assertEqual(frames[0]["publication"]["reason"], "watermark")

    def test_saved_mxcr_replay_to_online_builder(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            rows, acquisition = self.build_fixture(root / "fixture", True)
            export = root / "mxcr"
            self.make_mxcr_export(export, rows, acquisition)
            output = root / "frames.jsonl"
            port = available_ports()
            input_endpoint = f"tcp://127.0.0.1:{port}"
            output_endpoint = f"tcp://127.0.0.1:{port + 1}"
            results = Queue()

            def execute(function, *args, **kwargs):
                try:
                    results.put(function(*args, **kwargs))
                except Exception as error:
                    results.put(error)

            receiver = Thread(target=execute, args=(receive_frames, output_endpoint, output, 5000))
            builder = Thread(target=execute, args=(run_builder, input_endpoint, output_endpoint, root / "builder"),
                             kwargs={"timeout_ms": 4000, "io_timeout_ms": 5000})
            receiver.start()
            builder.start()
            try:
                replay(export, input_endpoint, timeout_ms=5000)
            finally:
                builder.join(8)
                receiver.join(8)
            self.assertFalse(builder.is_alive())
            self.assertFalse(receiver.is_alive())
            outcomes = [results.get_nowait(), results.get_nowait()]
            self.assertTrue(all(not isinstance(item, Exception) for item in outcomes), outcomes)
            frames = [json.loads(line) for line in output.read_text().splitlines()]
            self.assertEqual(len(frames), 3)
            self.assertEqual(sum(len(w["hits"]) + len(w["late_hits"]) for frame in frames
                                 for layer in frame["layers"].values() for w in layer["windows"]), 4)
            self.assertEqual(frames[0]["publication"]["reason"], "watermark")

            for source in SOURCES[:-1]:
                self.assertEqual((root / "builder" / f"{source}.mxcr").read_bytes(),
                                 (export / f"{source}.mxcr").read_bytes())
            expected = build_temp_tf(rows, acquisition)["frames"][0]
            self.assertEqual({k: v for k, v in frames[0].items() if k != "publication"}, expected)

    def test_timeout_persists_late_hits_without_republication(self):
        for batch in (False, True):
            with self.subTest(batch=batch):
                self.check_timeout_and_late_hits(batch)

    def check_timeout_and_late_hits(self, batch):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            rows, acquisition = self.build_fixture(root / "fixture", True)
            sync = {"schema": SYNC_SCHEMA, "acquisition": acquisition,
                    "logical_tile_to_gta": {f"layer{i}": list(range(12)) for i in range(6)}}
            chips = {f"layer{i}": f"chip{i}" for i in range(6)}
            by_source = {source: [row for row in rows if row["source_id"] == source] for source in SOURCES}
            port = available_ports()
            input_endpoint = f"tcp://127.0.0.1:{port}"
            output_endpoint = f"tcp://127.0.0.1:{port + 1}"
            output = root / "frames.jsonl"
            results = Queue()

            def execute(function, *args, **kwargs):
                try:
                    results.put(function(*args, **kwargs))
                except Exception as error:
                    results.put(error)

            receiver = Thread(target=execute, args=(receive_frames, output_endpoint, output, 5000))
            builder = Thread(target=execute, args=(run_builder, input_endpoint, output_endpoint, root / "builder"),
                             kwargs={"timeout_ms": 100, "io_timeout_ms": 5000})
            receiver.start()
            builder.start()
            profile = dict(info_high=1, field=1, flags=0, sequence_modulus=256)

            def events():
                for layer, source in enumerate(SOURCES[:-1]):
                    yield "mxcr", source, header({"source": {"chip_index": layer, "chip_name": chips[source]}})
                for source in SOURCES:
                    if source != "layer0":
                        for row in by_source[source]:
                            yield "sync", source, json.dumps(row).encode()
                for source in SOURCES:
                    if source != "layer0":
                        yield "watermark", source, b'{"frame":0}'
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    if output.exists() and output.stat().st_size:
                        break
                    time.sleep(0.01)
                else:
                    raise AssertionError("Timeout did not publish the incomplete TF")
                ordinal = 0
                for original in by_source["layer0"]:
                    row = original.copy()
                    if row["kind"] == "pixel_data":
                        tile, x, z = (row.pop(key) for key in ("tile", "pixel_x", "pixel_z"))
                        yield "mxcr", "layer0", data_record(tile, row["local_sync_count"], ordinal,
                                                              [(x, z)], profile)
                        row.update(packet=ordinal, pixel=0)
                        ordinal += 1
                    yield "sync", "layer0", json.dumps(row).encode()
                yield "watermark", "layer0", b'{"frame":0}'

            try:
                send_input(sync, chips, events(), input_endpoint, timeout_ms=5000, batch=batch)
            finally:
                builder.join(8)
                receiver.join(8)
            self.assertFalse(builder.is_alive())
            self.assertFalse(receiver.is_alive())
            outcomes = [results.get_nowait(), results.get_nowait()]
            self.assertTrue(all(not isinstance(item, Exception) for item in outcomes), outcomes)
            frames = [json.loads(line) for line in output.read_text().splitlines()]
            self.assertEqual([frame["index"] for frame in frames], [0, 1, 2])
            self.assertEqual(frames[0]["publication"]["reason"], "timeout")
            self.assertEqual(frames[0]["layers"]["layer0"]["windows"], [])
            audit = [json.loads(line) for line in (root / "builder/audit.jsonl").read_text().splitlines()]
            self.assertTrue(any(event["kind"] == "late_hit" and event["frame"] == 0 for event in audit))
            self.assertTrue((root / "builder/layer0.mxcr").stat().st_size)
            self.assertTrue((root / "builder/input-journal.jsonl").stat().st_size)

    def test_missing_empty_packet_withholds_watermark(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            rows, acquisition = self.build_fixture(root / "fixture", False)
            export = root / "mxcr"
            self.make_mxcr_export(export, rows, acquisition)
            path = export / "layer1.mxcr"
            with path.open("rb") as stream:
                file_header = read_header(stream).raw
                packets = list(records(stream))
            path.write_bytes(file_header + b"".join(packet.raw for packet in packets[1:]))
            manifest_path = export / "manifest.json"
            manifest = json.loads(manifest_path.read_text())
            manifest["sources"][1]["sha256"] = digest(path)
            manifest_path.write_text(json.dumps(manifest))
            output = root / "frames.jsonl"
            port = available_ports()
            input_endpoint = f"tcp://127.0.0.1:{port}"
            output_endpoint = f"tcp://127.0.0.1:{port + 1}"
            results = Queue()

            def execute(function, *args, **kwargs):
                try:
                    results.put(function(*args, **kwargs))
                except Exception as error:
                    results.put(error)

            receiver = Thread(target=execute, args=(receive_frames, output_endpoint, output, 5000))
            builder = Thread(target=execute, args=(run_builder, input_endpoint, output_endpoint, root / "builder"),
                             kwargs={"timeout_ms": 4000, "io_timeout_ms": 5000})
            receiver.start()
            builder.start()
            try:
                replay(export, input_endpoint, timeout_ms=5000)
            finally:
                builder.join(8)
                receiver.join(8)
            self.assertFalse(builder.is_alive())
            self.assertFalse(receiver.is_alive())
            outcomes = [results.get_nowait(), results.get_nowait()]
            self.assertTrue(all(not isinstance(item, Exception) for item in outcomes), outcomes)
            frames = [json.loads(line) for line in output.read_text().splitlines()]
            self.assertEqual(frames[0]["publication"]["reason"], "timeout")
            self.assertIn("layer1", frames[0]["publication"]["missing_watermarks"])
            self.assertEqual(frames[0]["completeness"], "incomplete")
            self.assertEqual(frames[0]["occupancy"], "unknown")

    def test_receiver_rejects_repeated_hit(self):
        with TemporaryDirectory() as temp:
            rows, acquisition = self.build_fixture(Path(temp), True)
            frame = build_temp_tf(rows, acquisition)["frames"][0]
            frame["publication"] = {"reason": "watermark", "missing_watermarks": []}
            seen = set()
            _validate_frame(frame, 0, seen, None)
            frame["index"] = 1
            frame["board_start_tick"] = frame["board_end_tick"]
            frame["board_end_tick"] += 1
            with self.assertRaisesRegex(ValueError, "duplicate hit"):
                _validate_frame(frame, 1, seen, frame["board_start_tick"])

    def test_watermark_waits_for_cross_boundary_clock_alignment(self):
        with TemporaryDirectory() as temp:
            rows, acquisition = self.build_fixture(Path(temp), True)
            layer = [row for row in rows if row["source_id"] == "layer2"]
            delayed = layer[-1]
            self.assertEqual(delayed["kind"], "periodic_trigger")
            builder = OnlineTFBuilder(acquisition, timeout_ms=100)
            self.addCleanup(builder.close)
            for row in rows:
                if row is not delayed:
                    builder.observation(row, 0)
            for source in SOURCES:
                builder.watermark(source, 0)
            self.assertEqual(builder.ready(50), [])
            builder.observation(delayed, 60)
            frame, = builder.ready(60)
            self.assertEqual(frame["publication"]["reason"], "watermark")
            end = frame["layers"]["layer2"]["windows"][0]["board_end_tick"]
            self.assertEqual(end, [11_000_000, 1])

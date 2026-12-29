"""Read back count/time/end receipts from independent tracking and acquisition evidence."""
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from calibration.mosaix_run_verify import _digest, _timed_sets, alignment, identity_digest
from calibration.mosaix_tf_audit import Audit
from validation.test_measured_quality import encode


class TimedVerifyTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.run = Path(temp.name)/"run-93-test"
        self.folder = self.run/"mille"
        self.folder.mkdir(parents=True)
        (self.run/"builder").mkdir()
        self.origin = self.run/"builder/acquisition.jsonl"
        self.windows = [0, 9, 10, 20, 22, 26, 31, 33, 70]
        self.write_offsets()
        self.counts = {0: 1, 1: 1, 2: 0, 3: 1, 4: 3, 5: 0, 6: 2, 7: 0}
        self.manifest = dict(config=dict(run_number=93, workers=1, alignment=dict(
            accepted_tracks_per_batch=3, max_set_seconds=.0005)),
            parameters={"MosaixMille:output": "/work/mille"}, sha256={"geometry.xml": "base"})

    def write_offsets(self):
        self.origin.write_text("".join(json.dumps(dict(run_id=self.run.name, run_number=93,
            timeframe_id=tf, offset=start))+"\n" for tf, start in enumerate(self.windows)))

    def audit(self):
        audit = Audit(dict(accepted=len(self.windows), stream_id=42), 93)
        audit.events = len(self.counts)
        audit.by_version[0] = [audit.events, sum(self.counts.values()), sum(self.counts.values())]
        for tf, n in self.counts.items():
            audit.child("tracking", tf, tf, 0, tracks=n, selected=n)
        return audit

    def test_reproduce_exact_boundaries(self):
        # A child with no selected tracks at the exact limit closes the
        # interval starting at 0. TF 8 has no children, so it cannot seal.
        with closing(self.audit()) as audit:
            result = _timed_sets(self.run, audit, 3, 10)
        self.assertEqual(result[0], [(2, 0, 9, "time"), (3, 20, 22, "count"),
                                     (3, 22, 31, "count")])

    def test_version_changes_and_empty_parents(self):
        self.counts = {0: 1, 1: 1, 3: 1, 5: 0, 7: 1}
        with closing(self.audit()) as audit:
            audit.set_versions([0, 3])
            result = _timed_sets(self.run, audit, 3, 10)
        self.assertEqual(result[0], [(2, 0, 9, "end")])
        self.assertEqual(result[1], [(1, 20, 20, "time"), (1, 33, 33, "end")])

    def test_bad_acquisition_data(self):
        original = self.origin.read_text()
        for bad in (original.replace('"offset": 10', '"offset": 8'),
                    original.replace('"timeframe_id": 2', '"timeframe_id": 1'),
                    original.replace(self.run.name, "wrong"), original[:-1]):
            self.origin.write_text(bad)
            with closing(self.audit()) as audit, self.assertRaisesRegex(ValueError, "acquisition"):
                _timed_sets(self.run, audit, 3, 10)

    def fixture(self, timed=True):
        # Two tracks, timer witness, then a full count set and one end tail.
        self.counts = {0: 1, 1: 1, 2: 0, 3: 1, 4: 3}
        self.windows = self.windows[:5]
        self.write_offsets()
        if timed:
            groups = [(2, "time", 0, 9), (3, "count", 20, 22), (1, "end", 22, 22)]
        else:
            groups = [(3, "count", 0, 20), (3, "count", 22, 22)]
            self.manifest["config"]["alignment"].pop("max_set_seconds")
            self.manifest["config"]["workers"] = 4
            self.origin.unlink()
        identity = dict(base_geometry_sha256="base")
        snapshot = identity_digest([identity, 0, []])
        positions = [dict(layer=layer, tile=tile) for layer in range(6) for tile in range(12)]
        (self.folder/"v0.surfaces.json").write_text(json.dumps(dict(positions=positions, snapshot_sha256=snapshot)))
        (self.folder/"v0.stats.json").write_text(json.dumps(dict(eos=True, run_number=93, version=0,
            resolved_tracks=6, accepted_tracks=6, batch_sequence=2, batch_size=3, batch_tracks=int(timed))))
        (self.run/"tracks.jsonl").touch()
        batches = [[] for _ in groups]
        record = index = 0
        with (self.folder/"events.jsonl").open("w") as stream:
            for tf, n in self.counts.items():
                tracks = []
                for i in range(n):
                    local = len(batches[index])
                    tracks.append(dict(record=record, batch_sequence=index, batch_record=local,
                                       track=i, committed_unix_ns=record * 10**10))
                    batches[index].append(dict(record=local, version=0, run_number=93, input_sequence=tf,
                        tf_id=tf, event_number=0, track_index=i, committed_unix_ns=record * 10**10))
                    record += 1
                    if len(batches[index]) == groups[index][0]:
                        index += 1
                print(json.dumps(dict(run=93, sequence=tf, tf=tf, version=0, event=0, tracks=tracks)), file=stream)
        for ordinal, (n, reason, first, last) in enumerate(groups):
            complete = reason != "end"
            stem = f"v0-batch-{ordinal}"
            path = self.folder/(stem + (".complete.json" if complete else ".incomplete.json"))
            binary = self.folder/(stem + (".mille.dat" if complete else ".incomplete.mille.dat"))
            binary.write_bytes(encode([(.001, [1.], {100: 1.})])*n)
            doc = dict(schema="mosaix-versioned-mille-batch-v1", applied=False, run_id=self.run.name,
                       run_number=93, pede_eligible=complete, mille="/work/mille/"+binary.name,
                       batch_sequence=ordinal, batch_size=n if complete else 3,
                       status="pending" if complete else "incomplete", version=0, parent_version=0,
                       identity=identity, snapshot_sha256=snapshot,
                       fit_id=identity_digest([self.run.name, 93, snapshot, ordinal]),
                       accepted_tracks=n, events=batches[ordinal], binary_sha256=_digest(binary))
            if timed:
                doc.update(track_limit=3, max_set_windows=10, first_window=first, last_window=last,
                           close_reason=reason)
            path.write_text(json.dumps(doc))

    def check(self):
        with closing(self.audit()) as audit:
            return alignment(self.run, self.manifest, audit, 6, 6)

    def test_readback_and_tamper(self):
        self.fixture()
        self.assertEqual(self.check(), dict(selected=6, complete_batches=2, partial_tracks=1))
        path = self.folder/"v0-batch-0.complete.json"
        original = json.loads(path.read_text())
        for change in [dict(track_limit=2), dict(batch_size=3), dict(max_set_windows=9),
                       dict(first_window=1), dict(last_window=10), dict(close_reason="count"),
                       dict(binary_sha256="wrong"), dict(events=list(reversed(original["events"])))]:
            path.write_text(json.dumps(dict(original, **change)))
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.check()
        path.write_text(json.dumps(original))
        # The next track now arrives before the timer expires. The claimed
        # two-track close would be premature; the verifier must demand three.
        self.windows[1:4] = [7, 8, 9]
        self.write_offsets()
        with self.assertRaisesRegex(ValueError, "Alignment statistics"):
            self.check()

    def test_legacy_count_only_readback_needs_no_acquisition(self):
        self.fixture(timed=False)
        self.assertEqual(self.check(), dict(selected=6, complete_batches=2, partial_tracks=0))

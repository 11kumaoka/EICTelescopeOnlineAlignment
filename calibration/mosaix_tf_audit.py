"""Post-drain MXTF audit. v3 pins one stream and enforces tfID == sequence."""
from bisect import bisect_right
from collections import defaultdict
import json
import sqlite3

from visualization.mosaix.attempts import AttemptVerifier


def unsigned(value):
    if type(value) is not int or not 0 <= value < 2**64:
        raise ValueError(f"Invalid unsigned identity or count: {value!r}")
    return value


class Audit:
    # SQLite's empty filename creates a private temporary database, removed
    # on close. Keep only bounded page caches and one decoded event in Python.
    stages = ("queued", "accepted", "ack", "emitted", "finished", "unfolded", "monitored")
    child_stages = ("children", "tracking", "mille", "podio")

    def __init__(self, boundary, number):
        if "accepted" in boundary:
            self.count = unsigned(boundary["accepted"])
        else:
            self.count = unsigned(boundary["eos_sequence"])
            if self.count != unsigned(boundary["data_messages_emitted"]):
                raise ValueError("Inconsistent EOS")
        stream = boundary["stream_id"]
        self.stream = None if stream is None and not self.count else unsigned(stream)
        self.number = number
        self.starts = [0]
        self.by_version = defaultdict(lambda: [0, 0, 0])  # children, resolved, selected
        self.reacks = self.reordered = 0
        self.previous = -1
        self.errors = []
        self.invalid_children = set()
        self.db = sqlite3.connect("")
        self.db.executescript("""
            PRAGMA cache_size=-4096;
            PRAGMA journal_mode=OFF;
            CREATE TABLE physics(seq INTEGER, idx INTEGER, event INTEGER UNIQUE,
                                 child_pos INTEGER, track_pos INTEGER, PRIMARY KEY(seq,idx)) WITHOUT ROWID;
            CREATE TABLE tf(seq INTEGER PRIMARY KEY, mask INTEGER DEFAULT 0, expected INTEGER);
            CREATE TABLE child(seq INTEGER, idx INTEGER, mask INTEGER DEFAULT 0,
                               tracks INTEGER, selected INTEGER, PRIMARY KEY(seq,idx)) WITHOUT ROWID;
        """)

    def close(self):
        self.db.close()

    def problem(self, message):
        if len(self.errors) < 10:
            self.errors.append(message)

    def identity(self, seq, tf):
        if unsigned(seq) != unsigned(tf) or seq >= self.count:
            raise ValueError(f"Unexpected (stream, sequence, TF) {(self.stream, seq, tf)}")

    def parent(self, stage, seq, tf, expected=None):
        self.identity(seq, tf)
        bit = 1 << self.stages.index(stage)
        if stage == "finished":
            self.reordered += int(seq < self.previous)
            self.previous = seq
        if stage == "unfolded":
            unsigned(expected)
        change = self.db.execute("""
            INSERT INTO tf(seq, mask, expected) VALUES(?,?,?)
            ON CONFLICT(seq) DO UPDATE SET mask=mask | excluded.mask,
            expected=coalesce(excluded.expected, expected) WHERE (mask & excluded.mask)=0
        """, (seq, bit, expected))
        if not change.rowcount:
            self.problem(f"duplicate {stage} {(self.stream, seq, tf)}")

    def transport(self, lines):
        for line in lines:
            stage, stream, seq, tf = line.split()
            stream, seq, tf = map(int, (stream, seq, tf))
            if stream != self.stream:
                raise ValueError(f"Wrong stream {stream} at {seq}")
            self.identity(seq, tf)
            if stage in ("ack", "reack"):
                required = 3 if stage == "ack" else 7
                row = self.db.execute("SELECT mask FROM tf WHERE seq=?", (seq,)).fetchone()
                if not row or (row[0] & required) != required:
                    self.problem(f"premature {stage} {(stream, seq, tf)}")
            if stage == "reack":
                self.reacks += 1
            elif stage in self.stages[:5]:
                self.parent(stage, seq, tf)
            else:
                raise ValueError(f"Failed or unknown transport stage {stage} at {seq}")

    def child(self, stage, seq, tf, idx, tracks=None, selected=None):
        self.identity(seq, tf)
        unsigned(idx)
        bit = 1 << self.child_stages.index(stage)
        # Tracking is loaded first. Compare each downstream count with that
        # particular child, not just the total across a run.
        change = self.db.execute("""
            INSERT INTO child VALUES(?,?,?,?,?)
            ON CONFLICT(seq,idx) DO UPDATE SET mask=mask | excluded.mask,
                tracks=coalesce(tracks,excluded.tracks), selected=coalesce(selected,excluded.selected)
            WHERE (mask & excluded.mask)=0 AND (tracks IS NULL OR excluded.tracks IS NULL
                OR tracks=excluded.tracks) AND (selected IS NULL OR excluded.selected IS NULL
                OR selected=excluded.selected)
        """, (seq, idx, bit, tracks, selected))
        if not change.rowcount:
            self.invalid_children.add(stage)
            self.problem(f"duplicate or inconsistent {stage} {(self.stream, seq, tf, idx)}")

    def check_run(self, number):
        if unsigned(number) != self.number:
            raise ValueError("Wrong run number in audit")

    def set_versions(self, starts):
        if (not starts or starts[0] != 0 or starts != sorted(set(starts))
                or any(unsigned(start) >= self.count for start in starts[1:])):
            raise ValueError("Invalid Geometry boundaries")
        self.starts = starts

    def check_version(self, version, sequence=0):
        if unsigned(version) != bisect_right(self.starts, unsigned(sequence)) - 1:
            raise ValueError(f"Unexpected Geometry version {version} at TF {sequence}")

    def parent_counts(self):
        ends = self.starts[1:] + [self.count]
        return {str(i): end - start for i, (start, end) in enumerate(zip(self.starts, ends))}

    def load(self, run):
        with (run / "transport.log").open() as lines:
            self.transport(lines)
        if self.count or (run / "parents.jsonl").exists():
            with (run / "parents.jsonl").open() as lines:
                for row in map(json.loads, lines):
                    self.check_run(row["run"])
                    self.check_version(row["alignmentVersion"], row["inputSequence"])
                    self.parent("unfolded", row["inputSequence"], row["tfID"], row["children"])
        if self.count or (run / "monitored.txt").exists():
            with (run / "monitored.txt").open() as lines:
                for line in lines:
                    number, tf, version = map(int, line.split())
                    self.check_run(number)
                    self.check_version(version, tf)
                    self.parent("monitored", tf, tf)
        # Keep offsets instead of retaining all fitted states in memory.
        with (run / "children.jsonl").open("rb") as lines:
            while True:
                pos = lines.tell()
                line = lines.readline()
                if not line:
                    break
                row = json.loads(line)
                self.check_run(row["run"])
                self.check_version(row["alignmentVersion"], row["inputSequence"])
                self.child("children", row["inputSequence"], row["tfID"], row["eventID"])
                self.db.execute("INSERT INTO physics VALUES(?,?,?,?,NULL)",
                                (row["tfID"], row["eventID"], unsigned(row["physicsEventNumber"]), pos))
        self.events, last = self.db.execute("SELECT count(*), max(event) FROM physics").fetchone()
        if self.events and last != self.events - 1:
            raise ValueError("Gap in physicsEventNumber")
        track_path = run / "tracks.jsonl"
        with track_path.open("rb") as lines, AttemptVerifier(track_path) as verifier:
            while True:
                pos = lines.tell()
                line = lines.readline()
                if not line:
                    break
                row = json.loads(line)
                verifier.check(row)
                selected = [track for track, decision in zip(row["resolvedTracks"],
                            row["alignmentDecisions"], strict=True) if decision == "accepted"]
                if selected != row["alignmentTracks"]:
                    raise ValueError("Resolved and selected tracks disagree")
                totals = self.by_version[bisect_right(self.starts, unsigned(row["tfID"])) - 1]
                totals[0] += 1
                totals[1] += len(row["resolvedTracks"])
                totals[2] += len(selected)
                self.child("tracking", row["tfID"], row["tfID"], row["eventID"],
                           len(row["resolvedTracks"]), len(selected))
                self.db.execute("UPDATE physics SET track_pos=? WHERE seq=? AND idx=?",
                                (pos, row["tfID"], row["eventID"]))

    def references(self, meta, children, tracks):
        self.check_run(meta["run"])
        self.check_version(meta["alignmentVersion"], meta["inputSequence"])
        self.identity(meta["inputSequence"], meta["tfID"])
        key = (meta["tfID"], unsigned(meta["eventID"]), unsigned(meta["physicsEventNumber"]))
        offsets = self.db.execute("SELECT child_pos, track_pos FROM physics WHERE seq=? AND idx=? AND event=?",
                                  key).fetchone()
        if not offsets or None in offsets:
            raise ValueError(f"Missing child or tracking audit for {key}")
        children.seek(offsets[0])
        tracks.seek(offsets[1])
        return json.loads(children.readline()), json.loads(tracks.readline())

    def totals(self):
        return self.db.execute("SELECT coalesce(sum(tracks),0), coalesce(sum(selected),0) FROM child").fetchone()

    def check_output(self, stage):
        bit = 1 << self.child_stages.index(stage)
        count = self.db.execute("SELECT count(*) FROM child WHERE mask & ?", (bit,)).fetchone()[0]
        if count != self.events or stage in self.invalid_children:
            raise ValueError(f"Inconsistent {stage} child identities or track counts")

    def finish(self, *, outputs=True):
        # Every child key is unique. Exactly N distinct indices in [0,N)
        # proves complete coverage, even for parents with no children.
        expected = empty = 0
        required = self.child_stages if outputs else ("children", "tracking")
        child_mask = sum(1 << self.child_stages.index(stage) for stage in required)
        rows = self.db.execute("""
            SELECT tf.seq, tf.mask, expected, count(idx), max(idx), sum((child.mask & ?) != ?)
            FROM tf LEFT JOIN child USING(seq) GROUP BY tf.seq ORDER BY tf.seq
        """, (child_mask, child_mask))
        for seq, mask, n, children, last, bad in rows:
            if seq != expected:
                self.problem(f"missing TF {(self.stream, expected, expected)}")
            expected = seq + 1
            if mask != (1 << len(self.stages)) - 1:
                missing = [s for i, s in enumerate(self.stages) if not mask & (1 << i)]
                self.problem(f"missing {missing} {(self.stream, seq, seq)}")
            if children != n or (children and last != n - 1) or bad:
                self.problem(f"child coverage mismatch {(self.stream, seq, seq)} expected={n}")
            empty += int(n == 0)
        if expected != self.count:
            self.problem(f"missing TF {(self.stream, expected, expected)}")
        orphan = self.db.execute("SELECT seq FROM child LEFT JOIN tf USING(seq) WHERE tf.mask IS NULL LIMIT 1").fetchone()
        if orphan:
            self.problem(f"orphan child at {orphan[0]}")
        if self.errors:
            raise ValueError("; ".join(self.errors))
        return dict(stream_id=self.stream, **{s: self.count for s in self.stages},
                    completed=self.count, zero_child_tfs=empty, repeated_acks=self.reacks,
                    finish_order_inversions=self.reordered, receiver_ack_verified=True,
                    sender_ack_verified=False)

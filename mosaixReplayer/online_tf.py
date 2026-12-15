"""Incremental online TempTF assembly with disk-backed late-data lookup."""
from collections import deque
from fractions import Fraction
from marshal import dumps, loads
import sqlite3
from tempfile import TemporaryDirectory

from mosaixReplayer.opaque_replay import SOURCES
from mosaixReplayer.temp_tf import BOARD, _validate_row
from simulation.timeframe_export import validate_acquisition


def _tick(value):
    # Unsigned clock deltas and sequence counts can both be 64 bits.
    return value.to_bytes(16, "big")


def _number(value):
    return int.from_bytes(value, "big")


def _scratch(directory):
    # The database is private to this session. Only unmarshal our own records.
    # Keep original layer rows for EOS if alignment fails, even after publication.
    # Index the two independent lookup paths: TF ownership and raw closing keys.
    db = sqlite3.connect(directory + "/index.sqlite")
    db.executescript("""
        PRAGMA journal_mode=OFF;
        PRAGMA synchronous=OFF;
        PRAGMA cache_size=-2048;
        CREATE TABLE board(i INTEGER PRIMARY KEY, tick BLOB UNIQUE);
        CREATE TABLE raw(source, data);
        CREATE INDEX raw_source ON raw(source);
        CREATE TABLE pending(source, tick, data);
        CREATE INDEX waiting ON pending(source);
        CREATE TABLE markers(source, i, data, PRIMARY KEY(source,i)) WITHOUT ROWID;
        CREATE TABLE sync(source, n, tick, data, owner, time, closed, PRIMARY KEY(source,n)) WITHOUT ROWID;
        CREATE INDEX by_frame ON sync(source,owner,n);
        CREATE TABLE closes(source, key, n, PRIMARY KEY(source,key)) WITHOUT ROWID;
        CREATE TABLE hits(source, n, late, data);
        CREATE INDEX by_window ON hits(source,n);
        CREATE TABLE audit(data);
    """)
    return db


class _Clock:
    def __init__(self, config, period):
        self.modulus = 1 << config["timestamp_counter_bits"]
        self.bound = min((self.modulus - 1) // 2, 2 * period)
        self.previous = None
        self.tick = 0
        self.sequence = -1
        self.gap = False

    def advance_sequence(self, row):
        sequence = row["sequence"]
        if sequence <= self.sequence:
            raise ValueError(f"Non-increasing source sequence for {row['source_id']}")
        self.gap |= sequence != self.sequence + 1
        self.sequence = sequence

    def advance(self, row):
        self.advance_sequence(row)
        if row["kind"] != "pixel_data":
            raw = row["clock_counter"]
            if self.previous is not None:
                delta = (raw - self.previous) % self.modulus
                if delta > self.bound:
                    raise ValueError("clock_discontinuity")
                self.tick += delta
            self.previous = raw


class _Layer(_Clock):
    """Align each SYNC once its bounding markers are known.

    The nth SYNC starts window n and closes n - 1. Store the exact interpolated
    time and owning board index on the SYNC itself, so a crossing window can
    use its successor without re-aligning earlier windows.
    """

    def __init__(self, config, board_hz, db):
        self.period = config["sync_period_ticks"]
        super().__init__(config, self.period)
        self.source = config["source_id"]
        self.window_modulus = 1 << config["window_counter_bits"]
        self.hz = config["nominal_hz"]
        self.board_hz = board_hz
        self.db = db
        self.anchor = None
        self.match_limit = -1
        self.pending = None
        self.queued = 0
        self.error = None
        self.first_progress = None
        self.last_sync = None
        self.first_sync_tick = None
        self.sync_count = self.aligned = 0
        self.unmatched = False

    def observe(self, row, builder):
        source, db = self.source, self.db
        data = dumps(row)
        db.execute("INSERT INTO raw VALUES (?,?)", (source, data))
        try:
            self.advance(row)
        except ValueError as exc:
            if str(exc) != "clock_discontinuity":
                raise
            self.error = str(exc)
        if self.error:
            return
        if row["kind"] == "pixel_data":
            self._hit(row, builder, data)
            return
        if self.first_progress is None:
            self.first_progress = row["sequence"]
        if row["kind"] == "periodic_trigger":
            # Keep just the queue head in memory. A lagging board can leave
            # arbitrarily many subsequent markers waiting on disk.
            if self.pending is None:
                self.pending = self.tick, data
                self.match(builder)
            else:
                db.execute("INSERT INTO pending VALUES (?,?,?)", (source, _tick(self.tick), data))
                self.queued += 1
            return

        n = self.sync_count
        if self.last_sync is None:
            self.first_sync_tick = self.tick
        else:
            start, previous = self.last_sync
            closed = (self.tick - start == self.period and
                      (row["local_sync_count"] - previous) % self.window_modulus == 1)
            db.execute("UPDATE sync SET closed=? WHERE source=? AND n=?", (closed, source, n - 1))
            if closed:
                key = _tick(row["clock_counter"]) + _tick(previous)
                old = db.execute("SELECT n FROM closes WHERE source=? AND key=?", (source, key)).fetchone()
                if old:
                    # Repeated raw counter pairs are ambiguous, including after wrap.
                    if old[0] is not None:
                        changed = db.execute("UPDATE hits SET n=NULL WHERE source=? AND n=?", (source, old[0]))
                        self.unmatched |= bool(changed.rowcount)
                    db.execute("UPDATE closes SET n=NULL WHERE source=? AND key=?", (source, key))
                else:
                    db.execute("INSERT INTO closes VALUES (?,?,?)", (source, key, n - 1))
        self.last_sync = self.tick, row["local_sync_count"]
        self.sync_count += 1
        if self.anchor and self.tick == self.anchor[0] and self.aligned == n:
            _, owner, board = self.anchor
            db.execute("INSERT INTO sync VALUES (?,?,?,?,?,?,NULL)",
                       (source, n, _tick(self.tick), data, owner, dumps([board, 1])))
            self.aligned += 1
        else:
            db.execute("INSERT INTO sync VALUES (?,?,?,?,NULL,NULL,NULL)",
                       (source, n, _tick(self.tick), data))
            if self.anchor and self.tick == self.anchor[0]:
                self._align(builder, self.anchor)

    def _hit(self, row, builder, data):
        key = _tick(row["clock_counter"]) + _tick(row["local_sync_count"])
        match = self.db.execute("""
            SELECT s.n,s.owner,e.tick FROM closes c
            JOIN sync s ON s.source=c.source AND s.n=c.n
            JOIN sync e ON e.source=c.source AND e.n=c.n+1
            WHERE c.source=? AND c.key=?""", (self.source, key)).fetchone()
        if match:
            n, owner, end = match
            late = self.tick > _number(end)
            if owner is not None and owner < builder.published_count:
                builder.late(self.source, owner, row)
        else:
            n, late = None, False
            self.unmatched = True
        self.db.execute("INSERT INTO hits VALUES (?,?,?,?)", (self.source, n, late, data))

    def match(self, builder):
        while self.pending and not self.error and builder.boundary_count:
            local, data = self.pending
            if self.anchor is None:
                if local or self.first_progress != 0:
                    self.error = "missing_startup_anchor"
                    return
                anchor = local, 0, 0
            else:
                prev, _, board = self.anchor
                if local <= prev:
                    self.error = "ambiguous_periodic_alignment"
                    return
                # Same rational limits as _match_markers, rounded inward to board ticks.
                scale = self.hz * 1_000_000
                elapsed = (local - prev) * self.board_hz
                margin = elapsed * builder.tolerance_ppm + 2_000_000 * (self.hz + self.board_hz)
                low = board + (elapsed * 1_000_000 - margin + scale - 1) // scale
                high = board + (elapsed * 1_000_000 + margin) // scale
                if low > builder.last_boundary:
                    return
                if self.anchor[1] == builder.boundary_count - 2 and builder.last_boundary <= high:
                    # The only later board marker satisfies both exact bounds.
                    anchor = local, builder.boundary_count - 1, builder.last_boundary
                else:
                    matches = self.db.execute(
                        "SELECT i,tick FROM board WHERE tick BETWEEN ? AND ? LIMIT 2",
                        (_tick(max(board + 1, low)), _tick(min(high, builder.last_boundary)))).fetchall()
                    if len(matches) != 1:
                        self.error = "ambiguous_periodic_alignment"
                        return
                    i, value = matches[0]
                    anchor = local, i, _number(value)
                self.match_limit = high
            self.pending = None
            if self.queued:
                ident, tick, next_data = self.db.execute(
                    "SELECT rowid,tick,data FROM pending WHERE source=? ORDER BY rowid LIMIT 1",
                    (self.source,)).fetchone()
                self.db.execute("DELETE FROM pending WHERE rowid=?", (ident,))
                self.pending = _number(tick), next_data
                self.queued -= 1
            self.db.execute("INSERT INTO markers VALUES (?,?,?)", (self.source, anchor[1], data))
            self._align(builder, anchor)
            self.anchor = anchor

    def _align(self, builder, anchor):
        local, index, board = anchor
        while self.aligned < self.sync_count:
            n = self.aligned
            tick, = self.db.execute("SELECT tick FROM sync WHERE source=? AND n=?", (self.source, n)).fetchone()
            tick = _number(tick)
            if tick > local:
                break
            if tick == local:
                owner, time = index, [board, 1]
            else:
                prev, _, start = self.anchor
                value = start + Fraction((tick - prev) * (board - start), local - prev)
                owner, = self.db.execute("SELECT i FROM board WHERE tick<=? ORDER BY tick DESC LIMIT 1",
                                         (_tick(int(value)),)).fetchone()
                time = [value.numerator, value.denominator]
            self.db.execute("UPDATE sync SET owner=?,time=? WHERE source=? AND n=?",
                            (owner, dumps(time), self.source, n))
            if owner < builder.published_count:
                for data, in self.db.execute("SELECT data FROM hits WHERE source=? AND n=?", (self.source, n)):
                    builder.late(self.source, owner, loads(data))
            self.aligned += 1

    def windows(self, owner):
        # Force the ownership index. A source-only scan for ORDER BY n would
        # revisit every prior window on some SQLite versions.
        for n, tick, data, time, closed, end_tick, end, end_time in self.db.execute("""
                SELECT s.n,s.tick,s.data,s.time,s.closed,e.tick,e.data,e.time
                FROM sync s INDEXED BY by_frame LEFT JOIN sync e ON e.source=s.source AND e.n=s.n+1
                WHERE s.source=? AND s.owner IS ? ORDER BY s.n""", (self.source, owner)):
            window = dict(start=loads(data), end=loads(end) if end else None,
                          start_local_tick=_number(tick), end_local_tick=_number(end_tick) if end_tick else None,
                          status="closed" if closed else "incomplete",
                          board_start_tick=loads(time) if time else None,
                          board_end_tick=loads(end_time) if end_time else None, hits=[], late_hits=[])
            for late, hit in self.db.execute("SELECT late,data FROM hits WHERE source=? AND n=? ORDER BY rowid",
                                             (self.source, n)):
                window["late_hits" if late else "hits"].append(loads(hit))
            yield window

    def issue(self):
        if self.sequence < 0:
            return "no_observations"
        return self.error or ("missing_startup_anchor" if self.anchor is None else None)

    def frame(self, index, count):
        issues = []
        layer = dict(start_marker=None, end_marker=None, windows=[], issues=issues)
        if self.issue():
            issues.append(self.issue())
            return layer
        markers = dict(self.db.execute("SELECT i,data FROM markers WHERE source=? AND i BETWEEN ? AND ?",
                                       (self.source, index, index + 1)))
        for i, name in enumerate(("start_marker", "end_marker"), index):
            if i in markers:
                layer[name] = loads(markers[i])
        if len(markers) != 2:
            issues.append("missing_periodic_marker")
        if self.gap:
            issues.append("observation_sequence_gap")
        if not self.sync_count:
            issues.append("no_sync_boundaries")
        elif self.first_sync_tick > self.period:
            owner, = self.db.execute("SELECT owner FROM sync WHERE source=? AND n=0",
                                     (self.source,)).fetchone()
            if owner is None or owner >= count or index <= owner:
                issues.append("missing_initial_sync")
        # A broken interval affects every frame up to and including its end.
        previous = self.db.execute("SELECT n,closed FROM sync WHERE source=? AND owner<? ORDER BY owner DESC,n DESC LIMIT 1",
                                   (self.source, index)).fetchone()
        if previous and not previous[1]:
            end = self.db.execute("SELECT owner FROM sync WHERE source=? AND n=?",
                                  (self.source, previous[0]+1)).fetchone()
            if not end or end[0] is None or end[0] >= index:
                issues.append("missing_sync_boundary" if end else "open_window")
        for window in self.windows(index):
            layer["windows"].append(window)
            if window["status"] != "closed":
                issue = "missing_sync_boundary" if window["end"] else "open_window"
                if issue not in issues:
                    issues.append(issue)
        if self.unmatched:
            issues.append("unmatched_hit")
        return layer

    def unassigned(self, count):
        if self.issue():
            for data, in self.db.execute("SELECT data FROM raw WHERE source=?", (self.source,)):
                yield loads(data)
        else:
            for owner in (count, None):
                for window in self.windows(owner):
                    yield window
            for data, in self.db.execute("SELECT data FROM hits WHERE source=? AND n IS NULL", (self.source,)):
                yield loads(data)


class OnlineTFBuilder:
    """Publish only once, after inclusive watermarks or the closing marker timeout."""

    def __init__(self, acquisition, timeout_ms=1000, tolerance_ppm=1000, *, on_audit=None, include_physics=True):
        if type(timeout_ms) is not int or timeout_ms <= 0:
            raise ValueError("timeout_ms must be positive")
        if type(tolerance_ppm) is not int or not 0 <= tolerance_ppm < 1_000_000:
            raise ValueError("Clock tolerance must be in [0, 1000000) ppm")
        self.settings = {s["source_id"]: s for s in validate_acquisition(acquisition)}
        if set(self.settings) != set(SOURCES) or self.settings[BOARD]["kind"] != "board":
            raise ValueError("Expected six MOSAIX layers and one trigger board")
        config = self.settings[BOARD]
        self.period = config["period_ticks"]
        self.modulus = 1 << config["periodic_counter_bits"]
        self.clock = _Clock(config, self.period)
        self.directory = TemporaryDirectory()
        self.db = _scratch(self.directory.name)
        self.layers = {s: _Layer(self.settings[s], config["nominal_hz"], self.db) for s in SOURCES[:-1]}
        self.timeout_ms = timeout_ms
        self.tolerance_ppm = tolerance_ppm
        self.watermarks = dict.fromkeys(SOURCES, -1)
        self.boundaries = deque()
        self.physics = deque()
        self.boundary_count = self.published_count = 0
        self.blocked = False
        self.on_audit = on_audit
        self.include_physics = include_physics

    def _audit(self, event):
        if self.on_audit:
            self.on_audit(event)
        else:
            self.db.execute("INSERT INTO audit VALUES (?)", (dumps(event),))

    def late(self, source, index, hit):
        self._audit(dict(kind="late_hit", frame=index, source=source, observation=hit))

    def observation(self, row, now_ms):
        source = row["source_id"]
        if source not in self.watermarks:
            raise ValueError(f"Unknown source: {source}")
        _validate_row(row, self.settings)
        if self.published_count and (row["kind"] == "pixel_data"
                                     or self.watermarks[source] < self.published_count - 1):
            self._audit(dict(kind="post_publication_candidate", source=source,
                             published_through=self.published_count - 1,
                             watermark=self.watermarks[source], observation=row))
        self.blocked = False
        if source != BOARD:
            self.layers[source].observe(row, self)
            return
        if not self.include_physics and row["kind"] == "physics_trigger":
            # Legacy sidecars number all rows. Ignore the trigger's clock
            # and payload without creating a false observation gap.
            self.clock.advance_sequence(row)
            return
        self.clock.advance(row)
        tick = self.clock.tick
        if row["kind"] == "physics_trigger":
            self.physics.append((tick, row.copy()))
            return
        if not self.boundaries:
            if row["sequence"] or row["periodic_id"]:
                raise ValueError("Missing observed board startup marker")
        else:
            steps = (row["periodic_id"] - self.boundaries[-1][1]["periodic_id"]) % self.modulus
            if not steps or tick - self.last_boundary != steps * self.period:
                raise ValueError("Inconsistent observed board periodic boundaries")
        self.last_boundary = tick
        self.boundaries.append((tick, row.copy(), now_ms))
        self.db.execute("INSERT INTO board VALUES (?,?)", (self.boundary_count, _tick(tick)))
        self.boundary_count += 1
        for layer in self.layers.values():
            # A later board boundary can make a formerly unique match ambiguous.
            if tick <= layer.match_limit and not layer.error:
                layer.error = "ambiguous_periodic_alignment"
            if layer.pending:
                layer.match(self)

    def watermark(self, source, frame):
        if (source not in self.watermarks or type(frame) is not int or frame < self.watermarks[source]
                or frame >= self.boundary_count - 1):
            raise ValueError("Invalid or decreasing watermark")
        self.watermarks[source] = frame
        self.blocked = False

    def is_ready(self, now_ms):
        return len(self.boundaries) >= 2 and (
            now_ms - self.boundaries[1][2] >= self.timeout_ms or
            (not self.blocked and min(self.watermarks.values()) >= self.published_count))

    def ready(self, now_ms):
        return list(self.iter_ready(now_ms))

    def iter_ready(self, now_ms):
        """Yield one TF at a time, including during timeout and EOS catch-up."""
        while self.is_ready(now_ms):
            index = self.published_count
            start, first, _ = self.boundaries[0]
            end, last, arrived = self.boundaries[1]
            missing = [s for s in SOURCES if self.watermarks[s] < index]
            layers = {s: layer.frame(index, self.boundary_count - 1) for s, layer in self.layers.items()}
            unresolved = [s for s, layer in layers.items()
                          if layer["start_marker"] is None or layer["end_marker"] is None
                          or any(w["status"] != "closed" or w["board_end_tick"] is None
                                 for w in layer["windows"])]
            if unresolved and now_ms - arrived < self.timeout_ms:
                self.blocked = True
                break
            issues = []
            if end - start != self.period:
                issues.append("missing_periodic_boundary")
            if self.clock.gap:
                issues.append("observation_sequence_gap")
            physics = []
            while self.physics and self.physics[0][0] < end:
                physics.append(self.physics.popleft()[1])
            publication = dict(reason="timeout" if missing or unresolved else "watermark",
                               missing_watermarks=missing)
            if unresolved:
                publication["unresolved_layers"] = unresolved
            complete = not (missing or unresolved or issues or any(layer["issues"] for layer in layers.values()))
            windows = [w for layer in layers.values() for w in layer["windows"]]
            late = any(w["late_hits"] for w in windows)
            payload = physics or late or any(w["hits"] for w in windows)
            self.boundaries.popleft()
            self.published_count += 1
            if self.published_count % 256 == 0:
                self.db.commit()
            yield dict(index=index, board_start_tick=start, board_end_tick=end,
                       board=dict(start=first.copy(), end=last.copy(), physics_triggers=physics, issues=issues),
                       layers=layers, publication=publication, has_late_data=late,
                       completeness="complete" if complete else "incomplete",
                       occupancy="nonempty" if payload else "empty" if complete else "unknown")

    def finish(self):
        if self.boundary_count >= 2:
            for _, row in self.physics:
                self._audit(dict(kind="unassigned", source=BOARD, observation=row))
            for source, layer in self.layers.items():
                for row in layer.unassigned(self.boundary_count - 1):
                    self._audit(dict(kind="unassigned", source=source, observation=row))
        return [loads(data) for data, in self.db.execute("SELECT data FROM audit")]

    def close(self):
        self.db.close()
        self.directory.cleanup()

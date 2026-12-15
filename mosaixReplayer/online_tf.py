"""Incremental, single-publication TempTF assembly from normalized observations."""
from copy import deepcopy

from mosaixReplayer.opaque_replay import SOURCES
from mosaixReplayer.temp_tf import BOARD, build_temp_tf


class OnlineTFBuilder:
    """Consume ordered observations and per-source completed-frame watermarks.

    A watermark N promises that no further observation from the source can
    change frames 0 through N, including windows crossing a frame boundary.
    """

    def __init__(self, acquisition, timeout_ms=1000, tolerance_ppm=1000):
        if type(timeout_ms) is not int or timeout_ms <= 0:
            raise ValueError("timeout_ms must be positive")
        self.acquisition = acquisition
        self.timeout_ms = timeout_ms
        self.tolerance_ppm = tolerance_ppm
        self.rows = []
        self.watermarks = dict.fromkeys(SOURCES, -1)
        self.boundary_times = []
        self.published = []
        self.audit = []
        self.emitted_hits = set()
        self.audited_hits = set()
        self.generation = 0
        self.blocked_generation = -1

    def observation(self, row, now_ms):
        source = row["source_id"]
        if source not in self.watermarks:
            raise ValueError(f"Unknown source: {source}")
        if self.published and (row["kind"] == "pixel_data"
                               or self.watermarks[source] < len(self.published) - 1):
            self.audit.append({"kind": "post_publication_candidate", "source": source,
                               "published_through": len(self.published) - 1,
                               "watermark": self.watermarks[source], "observation": deepcopy(row)})
        self.rows.append(deepcopy(row))
        self.generation += 1
        if source == BOARD and row["kind"] == "periodic_trigger":
            self.boundary_times.append(now_ms)

    def watermark(self, source, frame):
        if (source not in self.watermarks or type(frame) is not int or frame < self.watermarks[source]
                or frame >= len(self.boundary_times) - 1):
            raise ValueError("Invalid or decreasing watermark")
        self.watermarks[source] = frame
        self.generation += 1

    def is_ready(self, now_ms):
        index = len(self.published)
        if index + 1 >= len(self.boundary_times):
            return False
        timed_out = now_ms - self.boundary_times[index + 1] >= self.timeout_ms
        return (timed_out or (self.generation != self.blocked_generation
                             and all(value >= index for value in self.watermarks.values())))

    def ready(self, now_ms):
        """Return newly publishable frames; a timeout never changes a prior TF."""
        count = len(self.boundary_times) - 1
        if not self.is_ready(now_ms):
            return []
        document = build_temp_tf(self.rows, self.acquisition, tolerance_ppm=self.tolerance_ppm)
        self._audit_changes(document)
        result = []
        while len(self.published) < count:
            index = len(self.published)
            missing = [source for source in SOURCES if self.watermarks[source] < index]
            timed_out = now_ms - self.boundary_times[index + 1] >= self.timeout_ms
            if missing and not timed_out:
                break
            frame = deepcopy(document["frames"][index])
            unresolved = []
            for source, layer in frame["layers"].items():
                if (layer["start_marker"] is None or layer["end_marker"] is None
                        or any(window["status"] != "closed" or window["board_end_tick"] is None
                               for window in layer["windows"])):
                    unresolved.append(source)
            if unresolved and not timed_out:
                self.blocked_generation = self.generation
                break
            for source, layer in frame["layers"].items():
                for window in layer["windows"]:
                    for field in ("hits", "late_hits"):
                        retained = []
                        for hit in window[field]:
                            key = (source, hit["sequence"])
                            if key in self.emitted_hits or key in self.audited_hits:
                                self.audit.append({"kind": "duplicate_suppressed", "frame": index,
                                                   "source": source, "observation": deepcopy(hit)})
                            else:
                                self.emitted_hits.add(key)
                                retained.append(hit)
                        window[field] = retained
            frame["publication"] = {"reason": "timeout" if missing or unresolved else "watermark",
                                    "missing_watermarks": missing}
            if unresolved:
                frame["publication"]["unresolved_layers"] = unresolved
            if missing or unresolved:
                frame["completeness"] = "incomplete"
            windows = [window for layer in frame["layers"].values() for window in layer["windows"]]
            frame["has_late_data"] = any(window["late_hits"] for window in windows)
            has_payload = frame["board"]["physics_triggers"] or any(
                window["hits"] or window["late_hits"] for window in windows)
            frame["occupancy"] = ("nonempty" if has_payload else
                                  "empty" if frame["completeness"] == "complete" else "unknown")
            self.published.append(deepcopy(frame))
            result.append(frame)
        return result

    def _audit_changes(self, document):
        for original, latest in zip(self.published, document["frames"]):
            for source in SOURCES[:-1]:
                old = {hit["sequence"] for window in original["layers"][source]["windows"]
                       for field in ("hits", "late_hits") for hit in window[field]}
                for window in latest["layers"][source]["windows"]:
                    for field in ("hits", "late_hits"):
                        for hit in window[field]:
                            if hit["sequence"] not in old:
                                key = (source, hit["sequence"])
                                if key not in self.audited_hits:
                                    self.audited_hits.add(key)
                                    self.audit.append({"kind": "late_hit", "frame": original["index"],
                                                       "source": source, "observation": deepcopy(hit)})

    def finish(self):
        if len(self.boundary_times) >= 2:
            document = build_temp_tf(self.rows, self.acquisition, tolerance_ppm=self.tolerance_ppm)
            self._audit_changes(document)
            for source, entries in document["unassigned"].items():
                for entry in entries:
                    self.audit.append({"kind": "unassigned", "source": source, "observation": entry})
        return deepcopy(self.audit)

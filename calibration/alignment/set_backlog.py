"""Single-owner scheduling and progress for the streaming Track Set coordinator."""
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import shutil
import time

from calibration.alignment.wire_segments import WireBuffer, wire_directory


class Backlog:
    """Read ahead while all workers are busy. Only queue closed interval descriptors."""

    def __init__(self, coordinator, *, reclaim=False):
        self.owner = coordinator
        self.buffer = WireBuffer(wire_directory(coordinator.run, coordinator.acquisition))
        self.reclaim = reclaim
        self.waiting = deque()
        self.running = {}
        self.history = deque(maxlen=180)
        self.started = time.monotonic()
        self.next_sample = self.next_service = 0.
        self.joined = self.forming = self.finalized = self.completed = 0
        self.peak_queued = self.peak_bytes = 0
        # Completed sets after a gap count as final but cannot advance the release point.
        self.out_of_order = set()
        self.prefix = self.byte_end = self.tf_end = 0

    def observe(self, tf, selected):
        self.joined, self.forming = tf + 1, selected
        if time.monotonic() >= self.next_service:
            self.service()

    def enqueue(self, item):
        self.forming = 0
        self.waiting.append((item, time.monotonic()))
        self.service()

    def service(self):
        """Also called by the journal poll when the source is idle."""
        self.next_service = time.monotonic() + .2
        for task in list(self.running):
            if task.done():
                task.result()
                row, _ = self.running.pop(task)
                self.completed += 1
                self.finalized += row["last_tf"] - row["first_tf"] + 1
                self.out_of_order.add(row["set_id"])
        while self.prefix in self.out_of_order:
            row = self.owner.progress["sets"][self.prefix]
            if row["first_tf"] != self.tf_end or row["byte_start"] != self.byte_end:
                raise ValueError("Non-contiguous MXTF release boundary")
            if self.reclaim:
                self.owner.check_published(row)
            self.out_of_order.remove(self.prefix)
            self.prefix += 1
            self.byte_end, self.tf_end = row["byte_end"], row["last_tf"] + 1
        while self.waiting and len(self.running) < self.owner.jobs:
            item, ready = self.waiting.popleft()
            row = dict(item, history=[], status="QUEUED", tracks=item["selected"])
            with self.owner.lock:
                self.owner.progress["sets"].append(row)
                self.owner.report()
            self.running[self.pool.submit(self.owner.worker, row)] = row, ready
        self.peak_queued = max(self.peak_queued, len(self.waiting))
        self.publish()

    def publish(self, state="RUNNING"):
        now = time.monotonic()
        if state == "RUNNING" and now < self.next_sample:
            return
        self.next_sample = now + 1.
        sizes = self.buffer.snapshot()
        self.peak_bytes = max(self.peak_bytes, sizes["buffered_bytes"])
        if self.reclaim and self.byte_end and state != "FAILED":
            self.buffer.release_through(self.byte_end)
            sizes = self.buffer.snapshot()
            if state == "COMPLETED" and (sizes["released_bytes"] != self.byte_end or sizes["buffered_bytes"]):
                raise ValueError("MXTF journal did not close at the verified input boundary")
        wait_since = self.waiting[0][1] if self.waiting else now
        oldest = min([wait_since] + [ready for _, ready in self.running.values()])
        point = dict(elapsed_s=round(now-self.started, 3), queued_sets=len(self.waiting),
                     active_sets=len(self.running), pending_tf=self.joined-self.finalized,
                     buffered_bytes=sizes["buffered_bytes"])
        self.history.append(point)
        self.owner.write_backlog(dict(
            **point, run_id=self.owner.rid, state=state, jobs=self.owner.jobs,
            acquired_tf=self.joined, finalized_tf=self.finalized, contiguous_tf=self.tf_end,
            completed_sets=self.completed, forming_tracks=self.forming,
            target_tracks=self.owner.settings["tracks"], oldest_wait_s=round(now-wait_since, 3),
            oldest_unfinished_s=round(now-oldest, 3), peak_queued_sets=self.peak_queued,
            peak_buffered_bytes=self.peak_bytes, free_bytes=shutil.disk_usage(self.owner.run).free,
            retention=sizes["retention"], released_bytes=sizes["released_bytes"],
            history=list(self.history)))

    def run(self, intervals, finished, first_only):
        def poll():
            self.service()
            return finished()

        owner = self.owner
        with ThreadPoolExecutor(max_workers=owner.jobs) as self.pool:
            self.publish()
            for item in intervals(owner.run, owner.settings["tracks"], owner.settings["seconds"],
                                  finished=poll, observe=self.observe):
                self.enqueue(item)
                if first_only:
                    break
            while self.running:
                wait(self.running, timeout=.5, return_when=FIRST_COMPLETED)
                self.service()
        if not self.completed or self.tf_end != self.joined:
            raise ValueError("No admitted TFs" if not self.completed else "Incomplete Track Set coverage")

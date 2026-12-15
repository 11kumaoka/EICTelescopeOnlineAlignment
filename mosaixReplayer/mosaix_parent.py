"""Ordered, bounded local handoff from MXCR decode to parent TF assembly."""
from contextlib import ExitStack
import multiprocessing
import subprocess
from uuid import uuid4

from mosaixReplayer.online_tf import OnlineTFBuilder
from mosaixReplayer.opaque_replay import SOURCES
from mosaixReplayer.temp_tf_zmq import _encode


def _assemble(pipe, executable, endpoint, run, timeout, directory, capture):
    with pipe, ExitStack() as stack:
        acquisition = pipe.recv()
        sender = stack.enter_context(subprocess.Popen(
            [str(executable), endpoint, str(uuid4().int & (2**64 - 1))], stdin=subprocess.PIPE))
        audit = stack.enter_context((directory / "audit.jsonl").open("xb"))
        before = stack.enter_context(capture.open("xb")) if capture else None
        builder = OnlineTFBuilder(acquisition, timeout_ms=timeout, include_physics=False,
                                  on_audit=lambda event: audit.write(_encode(event)))
        stack.callback(builder.close)
        hz = builder.settings[SOURCES[-1]]["nominal_hz"]

        def publish(now):
            if not builder.is_ready(now):
                return
            for frame in builder.iter_ready(now):
                payload = _encode(dict(schema="mosaix-parent-tf-v1", run=run, board_hz=hz, frame=frame))
                if before:
                    before.write(payload)
                sender.stdin.write(payload)
                sender.stdin.flush()

        while True:
            batch = pipe.recv()
            if batch is None:
                break
            # Use timestamps from the decoder, including idle polls. A busy
            # worker must not turn already queued input into a spurious timeout.
            for now, source, value in batch:
                if source is None:
                    builder.observation(value, now)
                elif source:
                    builder.watermark(source, value)
                publish(now)
            audit.flush()
        if builder.boundary_count < 2:
            raise ValueError("At least two board periodic markers are required")
        publish(builder.boundaries[-1][2] + timeout)
        builder.finish()
        audit.flush()
        sender.stdin.write(f"EOS {builder.published_count}\n".encode())
        sender.stdin.close()
        if sender.wait() != 0:
            raise ValueError("ETFB sender failed before acknowledged EOS")
        pipe.send(builder.published_count)


class ParentPipeline:
    """Only the two local Python processes have access to this private pipe."""

    def __init__(self, executable, endpoint, run, timeout, directory, capture):
        ctx = multiprocessing.get_context("spawn")
        self.pipe, worker = ctx.Pipe()
        self.process = ctx.Process(target=_assemble, args=(worker, executable, endpoint, run, timeout,
                                                          directory, capture))
        self.process.start()
        worker.close()
        self.batch = []

    def start(self, acquisition):
        self.pipe.send(acquisition)

    def flush(self, now):
        # Poll for publication even on MXCR-only input or a quiet socket.
        self.pipe.send(self.batch or [(now, "", None)])
        self.batch.clear()

    def finish(self):
        self.pipe.send(None)
        try:
            count = self.pipe.recv()
        except EOFError as error:
            raise RuntimeError("Parent TF worker ended before acknowledged EOS") from error
        self.process.join()
        if self.process.exitcode:
            raise RuntimeError("Parent TF worker failed")
        return count

    def close(self):
        self.pipe.close()
        self.process.join()

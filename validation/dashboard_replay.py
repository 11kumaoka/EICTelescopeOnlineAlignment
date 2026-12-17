"""Generate real EICrecon snapshots from a seeded six-layer board-time simulation."""
import argparse
import json
from pathlib import Path
import random
import subprocess
import time

from geometry.mosaix import Geometry
from validation.check_mosaix_monitoring import board_run


def frames():
    rng = random.Random(42)
    for tf in range(480):
        base = 100 * (tf + 1)
        layers = {f"layer{i}": dict(issues=[], windows=[]) for i in range(6)}
        for n in range(10):
            x, y = rng.gauss(78, 24), rng.gauss(222, 68)
            dx, dy = rng.gauss(0, 2.2), rng.gauss(0, 6.5)
            for i, (key, layer) in enumerate(layers.items()):
                col = round(x + (i - 2) * dx + rng.gauss(0, 1.6))
                row = round(y + (i - 2) * dy + rng.gauss(0, 4))
                if not (0 <= col < 156 and 0 <= row < 444) or rng.random() < .02:
                    continue
                start = base + n * 10
                hit = dict(source_id=key, sequence=n, tile=2, pixel_x=col, pixel_z=row, signal=1)
                layer["windows"].append(dict(status="closed", board_start_tick=[start, 1],
                                             board_end_tick=[start + 5, 1], hits=[hit], late_hits=[]))
        yield dict(schema="mosaix-parent-tf-v1", board_hz=1_000_000, run=42, frame=dict(
            index=tf, board_start_tick=base, board_end_tick=base + 100,
            board=dict(physics_triggers=[], issues=[]),
            publication=dict(reason="watermark", missing_watermarks=[]),
            completeness="complete", has_late_data=False, occupancy="nonempty", layers=layers))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--stepped", action="store_true", help="Wait for browser acknowledgements")
    args = parser.parse_args()
    root = args.output.resolve()
    root.mkdir()
    compact = root / "geometry.xml"
    Geometry().write_xml(compact, acts_metadata=True)

    def send(command, log, receiver):
        with subprocess.Popen(command, stdin=subprocess.PIPE, text=True, stdout=log,
                              stderr=subprocess.STDOUT) as sender:
            try:
                for count, frame in enumerate(frames(), 1):
                    print(json.dumps(frame), file=sender.stdin)
                    if args.stepped and count in (40, 240, 480):
                        sender.stdin.flush()
                        deadline = time.monotonic() + 90
                        while not (root / f"seen-{count}").exists():
                            if time.monotonic() > deadline or receiver.poll() is not None or sender.poll() is not None:
                                raise RuntimeError(f"Missing browser acknowledgement at {count} TF")
                            time.sleep(.1)
                print("EOS 480", file=sender.stdin, flush=True)
                sender.stdin.close()
                if sender.wait(timeout=60):
                    raise RuntimeError("Board replay failed")
            finally:
                if sender.poll() is None:
                    sender.kill()

    board_run(args.build.resolve(), root / "receiver", compact, 4, reference=2, send=send, extra=[
        "-PMosaixMonitoring:snapshotEnabled=1", "-PMosaixMonitoring:snapshotIntervalSeconds=0.5",
        f"-PMosaixMonitoring:snapshotDirectory={root}/snapshots",
        "-PMosaixMonitoring:xBins=80", "-PMosaixMonitoring:yBins=80",
        "-PMosaixMonitoring:xMin=0.4", "-PMosaixMonitoring:xMax=4.1",
        "-PMosaixMonitoring:yMin=0.8", "-PMosaixMonitoring:yMax=10.2"])
    (root / "finished").touch()
    print((root / "snapshots/latest.json").read_text())


if __name__ == "__main__":
    main()

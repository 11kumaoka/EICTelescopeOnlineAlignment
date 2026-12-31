"""Run MOSAIX from file/live MXCR or external MXTF, optionally aligning independent track sets."""
import argparse
import json
import os
from pathlib import Path
import signal
import subprocess as sp
import sys
import tempfile
import time

from calibration import mosaix_run_control as rc
from calibration.alignment import set_outputs
from calibration.alignment.set_intervals import read, set_windows
from calibration.alignment.set_runner import Coordinator
from calibration.mosaix_inputs import resolve_inputs
from calibration.mosaix_stream import build_plugins, capture, check, check_intervals, commands, monitor
from research_common import digest, prefix, write_json
from visualization.mosaix.intervals import REFRESH_DEFAULTS, refresh_interval


def arguments(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config", type=Path, default=Path("configs/mosaix.json"))
    p.add_argument("--run", type=int, help="Run number (overrides config)")
    p.add_argument("--input", help="MXCR filename pattern, e.g. /data/{plane:02d}_run{run:06d}.mxcr")
    p.add_argument("--geometry", type=Path)
    p.add_argument("--mask", type=Path)
    p.add_argument("--workers", type=int, help="Acquisition workers")
    p.add_argument("--tracks", type=int, help="Accepted tracks per set (default 100)")
    p.add_argument("--set-seconds", type=float, help="Optional maximum set span in acquisition seconds")
    p.add_argument("--iterations", type=int, help="Maximum iterations per set")
    p.add_argument("--jobs", type=int, help="Concurrent sets")
    p.add_argument("--no-sets", action="store_true", help="Only acquisition, reconstruction and monitoring")
    p.add_argument("--direct-mxtf", action="store_true",
                   help="Accept external ack-v3 MXTF on host loopback port 5556, bypass the MXCR Builder")
    p.add_argument("--live", action="store_true", help="Receive native MXCR streams on host loopback")
    p.add_argument("--no-monitor", action="store_true", help="Only save the final monitoring archive")
    p.add_argument("--refresh", action="append", type=refresh_interval, default=[], metavar="VIEW=SECONDS",
                   help="Per-view monitor interval, repeatable: " + ", ".join(REFRESH_DEFAULTS))
    p.add_argument("--snapshot-interval-seconds", type=float,
                   help="Delay between ROOT snapshots and display-mask checks (default 2 seconds)")
    p.add_argument("--full-snapshot-every", type=int,
                   help="Complete ROOT every N publications, 1–32 (default 10, always complete at end)")
    p.add_argument("--wire-segment-tfs", type=int,
                   help="TFs per reclaimable MXTF file (default 1024, 0 keeps the full journal)")
    p.add_argument("--debug", action="store_true", help="Keep intermediate files")
    p.add_argument("--check", action="store_true", help="Validate inputs and frozen settings without Docker")
    p.add_argument("--inside", type=Path, help=argparse.SUPPRESS)
    return p.parse_args(argv)


def fields(obj, keys, name):
    if not isinstance(obj, dict):
        raise ValueError(f"Expected a JSON object for {name}")
    unknown = obj.keys() - set(keys.split())
    if unknown:
        raise ValueError(f"Unknown {name} options: {sorted(unknown)}")


def load_profile(path):
    """Resolve at most one setup. Keep geometry and MXCR paths relative to its file."""
    cfg = rc._read(path)
    if "setup" not in cfg:
        return cfg, path.parent
    fields(cfg, "setup run mask monitoring", "run preset")
    rc._integer(cfg.get("run"))
    name = cfg.pop("setup")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Expected a setup filename")
    setup_path = (path.parent / Path(name).expanduser()).resolve()
    setup = rc._read(setup_path)
    reserved = setup.keys() & {"setup", "run", "mask", "monitoring"}
    if reserved:
        raise ValueError(f"Keep run-specific fields out of the shared setup: {sorted(reserved)}")
    return {**setup, **cfg}, setup_path.parent


def prepare(args, folder):
    """Freeze resolved inputs. Only the container paths differ from host preflight."""
    path = args.config.expanduser().resolve()
    cfg, base = load_profile(path)
    fields(cfg, "run geometry mask monitoring active_layers inputs workers clustering max_raw_hits_per_tf "
           "unfolder tracking sets integration_window_ps sync_mode reference_layer tf_width_us "
           "skip_reversed_stf wire_segment_tfs snapshot_interval_seconds snapshot_timing refresh_seconds full_snapshot_every", "run")
    monitoring = cfg.get("monitoring", {})
    fields(monitoring, "example_events", "monitoring")
    intervals = cfg.get("refresh_seconds", {})
    fields(intervals, " ".join(REFRESH_DEFAULTS), "refresh_seconds")
    if any(type(v) is not int or not 1 <= v <= 3600 for v in intervals.values()):
        raise ValueError("refresh_seconds values must be integers from 1 to 3600")
    number = args.run if args.run is not None else cfg.get("run")
    if number is None:
        raise ValueError("Specify --run NUMBER or set run in the configuration")
    rc._integer(number)
    if not args.geometry and "geometry" not in cfg:
        raise ValueError("Specify a geometry file in the configuration or with --geometry")
    geometry = rc._read((args.geometry or base / Path(cfg["geometry"]).expanduser()).expanduser().resolve())
    if len(geometry.get("updates", [])) > 1:
        raise ValueError("Use a geometry with a single starting pose")
    if not geometry.get("updates"):
        geometry["updates"] = [{}]
    direct = args.direct_mxtf
    if direct and (args.live or args.input is not None):
        raise ValueError("Choose one input: --direct-mxtf, --live or --input")
    inputs = cfg.get("inputs", {})
    if not isinstance(inputs, dict):
        raise ValueError("Expected an inputs object")
    if args.input is not None:
        if args.live:
            raise ValueError("Choose --input or --live")
        inputs["files"] = str(Path(args.input).expanduser().absolute())
    width = cfg.get("integration_window_ps", 50_000_000)
    if direct:
        planes = dict(active_layers=cfg.get("active_layers", list(range(len(geometry["layer_x_mm"])))),
                      layers=[], input_mode="direct-mxtf")
    else:
        planes = resolve_inputs(inputs, base, geometry, number, live=args.live,
                                active_layers=cfg.get("active_layers"), integration_window_ps=width)
    layers = planes["active_layers"]
    if not layers:
        raise ValueError("No active MOSAIX layers")
    ref = cfg.get("reference_layer", layers[0])
    mode = cfg.get("sync_mode", "periodic-trigger")
    if mode not in ("periodic-trigger", "hit-correlation"):
        raise ValueError("Expected periodic-trigger or hit-correlation")
    periodic = mode == "periodic-trigger"
    skip = cfg.get("skip_reversed_stf", periodic)
    if type(skip) is not bool or (not periodic and skip):
        raise ValueError("skip_reversed_stf applies only to periodic triggers")
    tf_width = cfg.get("tf_width_us", 600)
    if periodic and "tf_width_us" in cfg:
        raise ValueError("Periodic triggers define the TF width. Remove tf_width_us.")
    if not periodic and (type(tf_width) is not int or tf_width <= 0 or tf_width * 1_000_000 % width):
        raise ValueError("tf_width_us must cover a whole number of integration windows")

    tracking = {"chi2_cut_off": 10000., **cfg.get("tracking", {})}
    physical = len(geometry["layer_x_mm"])
    count = len(tracking.get("layers", layers))
    # Preserve acquisition-only defaults for existing four/five-plane profiles.
    default_sets = count == physical and count >= 6
    if default_sets:
        tracking.setdefault("recovery", "1")
    if physical != 6 or len(layers) < physical:
        tracking.setdefault("layers", layers)
    unfolder = dict(event_identification="time", min_track_hits=3, search_window_range=1)
    if physical == 4:
        unfolder["min_coincident_layers"] = 4
    unfolder.update(cfg.get("unfolder", {}))
    if "min_seed_layers" in tracking:
        seed_min = tracking.pop("min_seed_layers")
        rc._integer(seed_min, 3, count)
        if "min_track_hits" in cfg.get("unfolder", {}) and seed_min != unfolder["min_track_hits"]:
            raise ValueError("tracking.min_seed_layers conflicts with unfolder.min_track_hits")
        unfolder["min_track_hits"] = seed_min
    if unfolder["event_identification"] == "time":
        unfolder.setdefault("search_time_ns", width / 1000)
        unfolder.setdefault("max_residual", 5.)
    options = cfg.get("sets", {} if default_sets else False)
    if options is not False:
        fields(options, "tracks seconds jobs iterations policy min_layers require_endpoints max_outliers "
               "fixed_layers mode", "sets")
    selected = options is not False and not args.no_sets
    overrides = dict(tracks=args.tracks, seconds=args.set_seconds, iterations=args.iterations, jobs=args.jobs)
    if not selected and any(x is not None for x in overrides.values()):
        raise ValueError("Track set options require enabled sets")
    alignment = dict(accepted_tracks_per_batch=100, diagnostics=False, online=False, fit_only=False)
    sets = None
    if selected:
        sets = dict(tracks=100, seconds=None, iterations=12, jobs=2, debug=args.debug,
                    search_cut=tracking["chi2_cut_off"])
        for key, val in overrides.items():
            sets[key] = val if val is not None else options.get(key, sets[key])
        rc._integer(sets["jobs"], 1, 32)
        rc._integer(sets["iterations"], 1, 1000)
        if sets["seconds"] is not None:
            if direct:
                raise ValueError("Direct MXTF has no acquisition offsets. Use tracks without --set-seconds.")
            set_windows(sets["seconds"], width)
        minimum = options.get("min_layers", max(4, count - 1))
        rc._integer(minimum, 4, count)
        endpoints = options.get("require_endpoints", minimum < count)
        if type(endpoints) is not bool:
            raise ValueError("sets.require_endpoints must be boolean")
        if minimum == count:
            endpoints = False
        if options.get("mode", "xyzrxyz") != "xyzrxyz":
            raise ValueError("Iterative Track Sets use staged mode xyzrxyz")
        alignment.update(accepted_tracks_per_batch=sets["tracks"], mode="xyzrxyz",
                         fixed_layers=options.get("fixed_layers", []),
                         min_layers=minimum, require_endpoints=endpoints,
                         max_outliers=options.get("max_outliers", int(bool(endpoints) and minimum < count)))
        write_json(folder/"policy.json", options.get("policy", {}))

    same_run = cfg.get("run", number) == number
    mask = args.mask
    if mask is None and same_run and cfg.get("mask"):
        mask = path.parent / Path(cfg["mask"]).expanduser()
    if mask:
        (folder/"pixel_mask.json").write_bytes(rc._pixel_mask(mask.expanduser().resolve()))
    else:
        write_json(folder/"pixel_mask.json", [])
    write_json(folder/"geometry.json", geometry)
    config = dict(run_number=number, endpoint="tcp://127.0.0.1:5556", active_layers=layers,
                  integration_window_ps=width, clustering=cfg.get("clustering", True),
                  workers=args.workers if args.workers is not None else cfg.get("workers", 4),
                  max_raw_hits_per_tf=cfg.get("max_raw_hits_per_tf", 1000),
                  geometry=dict(config=str(folder/"geometry.json"), pose="corrected"),
                  pixel_mask_file=str(folder/"pixel_mask.json"), output_directory=str(folder/"runs"),
                  unfolder=unfolder, tracking=tracking, alignment=alignment,
                  monitoring=dict(reference_layer=ref, snapshots=True, builder_acquisition=True,
                                  compact_diagnostics=not args.debug,
                                  full_snapshot_every=(args.full_snapshot_every if args.full_snapshot_every is not None
                                                       else cfg.get("full_snapshot_every", 10))))
    if same_run:
        config["monitoring"].update(monitoring)
    for key in ("snapshot_interval_seconds", "snapshot_timing"):
        if key in cfg:
            config["monitoring"][key] = cfg[key]
    if args.snapshot_interval_seconds is not None:
        config["monitoring"]["snapshot_interval_seconds"] = args.snapshot_interval_seconds
    segment = args.wire_segment_tfs if args.wire_segment_tfs is not None else cfg.get("wire_segment_tfs", 1024)
    rc._integer(segment, 0)
    if selected:
        config["wire_segment_tfs"] = 0 if args.debug else segment
    if direct:
        config.update(input_mode="direct-mxtf", endpoint="tcp://0.0.0.0:5556")
        config["monitoring"]["builder_acquisition"] = False
    rc._validate(config)
    write_json(folder/"run.json", config)
    workflow = dict(live=args.live or direct, sync_mode="direct-mxtf" if direct else mode,
                    skip_reversed_stf=False if direct else skip, tf_width_us=None if direct else tf_width,
                    sets=sets, refresh_seconds={**intervals, **dict(args.refresh)})
    write_json(folder/"workflow.json", workflow)
    write_json(folder/"inputs.json", planes)
    # The replayer connects to the builder inside the container. In live mode
    # only Docker's host loopback publishes the individual receiver ports.
    docker = ["--mxtf-port", "5556"] if direct else []
    for row in planes["layers"]:
        addr, port = row["endpoint"].rsplit(":", 1)
        if addr != "tcp://127.0.0.1" or port == "5556":
            raise ValueError("Use 127.0.0.1 for MXCR and reserve port 5556 for MXTF")
        if args.live:
            docker.extend(["--mxcr-port", port])
            row["endpoint"] = "tcp://0.0.0.0:" + port
    for index, source in enumerate(planes.get("sources", [])):
        if "," in source["file"]:
            raise ValueError("Docker input filenames cannot contain commas")
        docker.extend(["--mxcr-input", source["file"]])
        source["file"] = f"/mxcr/{index}.mxcr"
    write_json(folder/"planes.json", planes)
    return config, workflow, docker


def preflight(args):
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp).resolve()
        config, workflow, _ = prepare(args, folder)
        saved = rc.configure(folder/"run.json")
        run = folder/"runs"/saved["run_id"]
        rc._validate_frozen(run, saved)
        sets = workflow["sets"]
        if sets:
            Coordinator(run, run, **sets, policy=read(folder/"policy.json"))
        print("Run", config["run_number"], "·", workflow["sync_mode"],
              "·", config["integration_window_ps"]/1_000_000, "µs/window",
              "·", f"{sets['tracks']} tracks/set" if sets else "acquisition only")
        tracking = config["tracking"]
        print("Geometry layers", len(read(folder/"geometry.json")["layer_x_mm"]),
              "· tracking", tracking.get("layers", config["active_layers"]),
              "· recovery", tracking.get("recovery", "0"))
        if sets:
            a = config["alignment"]
            print("Minimum alignment layers", a["min_layers"], "· endpoints", a["require_endpoints"],
                  "· max outliers", a["max_outliers"], "· fixed", a["fixed_layers"])
            print("Set duration", "unlimited" if sets["seconds"] is None else f'{sets["seconds"]} s',
                  "· iterations", sets["iterations"], "· concurrent sets", sets["jobs"])
            size = config["wire_segment_tfs"]
            print("MXTF buffer", f"{size} TF/file · release after verification" if size else "retain until end")
        print("Masked pixels", len(read(folder/"pixel_mask.json")),
              "· example events", len(config["monitoring"].get("example_events", [])))
        if args.direct_mxtf:
            print("External MXTF · ack-v3 · tcp://127.0.0.1:5556 · no MXCR builder")
        planes = read(folder/"inputs.json")
        for layer, row in zip(config["active_layers"], planes.get("sources", planes["layers"])):
            print(f"L{layer} · P{row.get('plane', layer):02d} ·", row.get("file", row["endpoint"]))
        return config["run_number"]


def verify(folder, run, config, workflow, report, transport):
    frames = transport["frames"]
    check(transport["integration_window_ps"] == config["integration_window_ps"], "Clock mismatch")
    result = dict(run_number=config["run_number"], timeframes=frames,
                  acquisition_resolved=report["tracks"], selected=report["selected"])
    if workflow["sync_mode"] == "periodic-trigger":
        skipped = transport.get("skipped_reversed_stf", 0)
        counters = transport["counters"]
        bounds = None
        if not workflow["live"]:
            with (folder/"replay.log").open() as log:
                data = next((line for line in log if line.startswith("{")), "") + log.read()
            replay = json.loads(data)
            intervals = frames + skipped + counters.get("trigger_id_gap", 0) + counters.get("unchanged_boundary", 0)
            check(replay["common_trigger_rounds"] == intervals + 1, "Trigger coverage mismatch")
            if replay.get("sources") and replay.get("incomplete_trigger_rounds") == 0:
                edges = {(s["first_trigger_id"], s["last_trigger_id"]) for s in replay["sources"]}
                check(len(edges) == 1, "Replay trigger boundaries disagree")
                bounds = edges.pop()
        result["excluded_trigger_ids"] = check_intervals(
            run/"builder", None, frames, skipped, config["active_layers"], counters=counters, bounds=bounds)
    if workflow["sets"]:
        totals = set_outputs.verify(run, run, check_root=True)
        check(totals["selected"] == result["selected"], "Set selection totals differ")
        result.update(totals)
    return result


def inside(folder):
    check(Path.cwd() == Path("/work") and Path("/.dockerenv").is_file(), "Use the host launcher")
    prefix()
    workflow = read(folder/"workflow.json")
    config = read(folder/"run.json")
    build_plugins(folder, config["tracking"].get("recovery", "0") != "0" or bool(workflow["sets"]))
    saved = rc.configure(folder/"run.json")
    run = folder/"runs"/saved["run_id"]
    write_json(folder/"configured.json", saved)
    args = commands(folder, run, config, workflow, policy=folder/"policy.json")
    report, transport, elapsed = capture(folder, run, config, **args)
    result = verify(folder, run, config, workflow, report, transport)
    result["elapsed_seconds"] = elapsed
    write_json(folder/"summary.json", result)
    print("Verified", result, flush=True)


def failed_capture(folder, code):
    """Keep a closed snapshot accessible without promoting or compacting a failed run."""
    from visualization.mosaix.archive import export
    target = folder/"monitor.partial.html"
    try:
        snapshots = list((folder/"runs").glob("run-*/snapshots/latest.json"))
        if len(snapshots) == 1:
            export(snapshots[0].parents[1], target, partial=True)
            print("Partial monitoring archive", target.resolve(), file=sys.stderr)
    except Exception as error:
        print("Partial archive unavailable:", error, file=sys.stderr)
    raise RuntimeError(f"Capture failed (exit {code}). See {folder.resolve()}")


def host(args):
    number = preflight(args)
    if args.check:
        print("Configuration OK (no Docker, tracking or fit executed)")
        return
    from visualization.mosaix.server import BUNDLE, SHA256
    check(BUNDLE.is_file() and digest(BUNDLE) == SHA256 and BUNDLE.with_name("LICENSE").is_file(),
          "Prepare the monitoring bundle with bash visualization/mosaix/prepare.sh")
    check(rc.PROVIDER.is_file(), f"Missing aligned tracking provider {rc.PROVIDER}")
    parent = Path("result")/f"run{number:06d}"
    parent.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="capture-", dir=parent)).resolve().relative_to(Path.cwd())
    print("Output", folder.resolve(), flush=True)
    config, workflow, docker = prepare(args, folder)
    check(config["run_number"] == number, "Run changed during preflight")
    env = dict(os.environ)
    for key in ("TESTBENCH_CONTAINER", "TESTBENCH_IMAGE", "TESTBENCH_PLATFORM"):
        env.pop(key, None)
    proc = sp.Popen(["bash", "environment/run.sh", *docker, "python3", "-Bu", "-m",
                     "calibration.mosaix_run", "--inside", str(folder)], env=env, start_new_session=True)
    server = None
    try:
        while proc.poll() is None:
            if not args.no_monitor and server is None:
                receipt = "ready.json" if args.direct_mxtf else "builder/ready.json"
                ready = [run for run in (folder/"runs").glob("run-*") if (run/receipt).is_file()]
                if len(ready) == 1:
                    server = monitor(folder, ready[0], workflow["refresh_seconds"])
            time.sleep(1)
        if proc.returncode:
            failed_capture(folder, proc.returncode)
        run = folder/"runs"/read(folder/"configured.json")["run_id"]
        from visualization.mosaix.archive import export
        if workflow["sets"]:
            set_outputs.archive(folder, run, workflow["sets"])
        saved = export(run, folder/"monitor.html", require_complete=True)
    except KeyboardInterrupt:
        if proc.poll() is None:
            proc.send_signal(signal.SIGINT)
            proc.wait(timeout=300)
        raise
    finally:
        if server is not None and server.poll() is None:
            server.terminate()
            server.wait(timeout=5)
    if workflow["sets"] and not args.debug:
        set_outputs.compact(folder, run, monitor=saved)
    print("Monitoring archive", (folder/"monitor.html").resolve(), flush=True)
    if not args.no_monitor and sys.platform == "darwin":
        sp.run(["open", str(folder/"monitor.html")], check=False)


if __name__ == "__main__":
    args = arguments()
    try:
        if args.inside is None:
            host(args)
        else:
            inside(args.inside)
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, sp.SubprocessError) as error:
        sys.exit(f"MOSAIX run failed: {error}")

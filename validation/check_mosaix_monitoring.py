"""Exercise parent hit monitoring through the real ETFB and EICrecon path."""

import argparse
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from geometry.mosaix import Geometry
from validation.check_direct_mxcr import run, wait_ready
from validation.check_mosaix_children import pixels, write_fixture


def board_fixture():
    """Include touching windows, identical CellIDs, missing coverage and no-child TFs."""
    for tf in range(3):
        base = 100 + 100 * tf
        layers = {f"layer{i}": {"issues": [], "windows": []} for i in range(6)}

        def hit_window(layer, start, end, *, late=False):
            source = f"layer{layer}"
            windows = layers[source]["windows"]
            hit = dict(source_id=source, sequence=len(windows), tile=0,
                       pixel_x=120, pixel_z=30, signal=1)
            windows.append(dict(
                status="closed" if end is not None else "incomplete",
                board_start_tick=[base + start, 1],
                board_end_tick=None if end is None else [base + end, 1],
                hits=[] if late else [hit], late_hits=[hit] if late else [],
            ))

        if tf == 1:
            for layer in range(6):
                hit_window(layer, 0, 30)
        if tf == 2:
            for layer in (0, 1):
                hit_window(layer, 0, 20)
                hit_window(layer, 20, 40)
            hit_window(1, 40, None)
            hit_window(1, 50, 60, late=True)
            layers["layer2"]["issues"].append("missing_periodic_marker")
        yield dict(schema="mosaix-parent-tf-v1", board_hz=1_000_000, run=42, frame=dict(
            index=tf, board_start_tick=base, board_end_tick=base + 100,
            board=dict(physics_triggers=[], issues=[]),
            publication=dict(reason="timeout" if tf == 2 else "watermark",
                             missing_watermarks=["layer2"] if tf == 2 else []),
            completeness="incomplete" if tf == 2 else "complete",
            has_late_data=tf == 2, occupancy="empty" if tf == 0 else "nonempty",
            layers=layers,
        ))


def parameters(output, geometry, reference):
    return [
        f"-Pdd4hep:xml_files={geometry}",
        "-Pacts:MaterialMap=",
        f"-PMosaixMonitoring:output={output / 'monitoring.root'}",
        f"-PMosaixMonitoring:referenceLayer={reference}",
        f"-Pmosaix_child_audit:output={output / 'children.jsonl'}",
        "-PMosaixTimeframeSplitter:min_track_hits=3",
    ]


def board_run(build, output, geometry, threads, *, reference=0, extra=(), send=None):
    output.mkdir()
    plugins = "log,dd4hep,evaluator,acts,algorithms_init,beam,TelescopeStreaming,MosaixSplitting,MosaixChildAudit,MosaixMonitoring"
    env = os.environ | {key: f"{build}:{os.environ.get(key, '')}"
                        for key in ("JANA_PLUGIN_PATH", "LD_LIBRARY_PATH")}
    with TemporaryDirectory(prefix="mosaix-monitoring-") as tmp, (output / "receiver.log").open("x") as log:
        endpoint = f"ipc://{tmp}/parent"
        ready = output / "ready.json"
        command = ["eicrecon", "-Pplugins_to_ignore=default", f"-Pplugins={plugins}",
                   f"-Pnthreads={threads}", "-Ptelescope_zmq_source:run_id=monitor-board",
                   f"-Ptelescope_zmq_source:ready_file={ready}", *parameters(output, geometry, reference), *extra,
                   f"mosaix-tf-ack:{endpoint}"]
        receiver = subprocess.Popen(command, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            wait_ready(ready, receiver)
            sender = [build / "streaming_zeromq/MosaixTimeframeSender", endpoint, "21"]
            with (output / "sender.log").open("x") as sender_log:
                if send:
                    send(sender, sender_log, receiver)
                else:
                    payload = "".join(json.dumps(frame) + "\n" for frame in board_fixture()) + "EOS 3\n"
                    subprocess.run(sender, input=payload, text=True, check=True, timeout=60,
                                   stdout=sender_log, stderr=subprocess.STDOUT)
            if receiver.wait(timeout=60):
                raise RuntimeError(f"EICrecon failed. See {output / 'receiver.log'}")
        finally:
            if receiver.poll() is None:
                receiver.kill()
                receiver.wait()


def read_root(root, reference, hit_counts, correlation_counts, *, windows=False):
    import ROOT

    source = ROOT.TFile.Open(str(root))
    if not source or source.IsZombie():
        raise ValueError(f"Unreadable ROOT {root}")
    maps = [f"hit_xy_l{layer}" for layer in range(6)]
    correlations = [f"corr_{axis}_ref{reference}_l{layer}" for axis in "xy"
                    for layer in range(6) if layer != reference]
    expected = dict(zip(maps + correlations, hit_counts + correlation_counts, strict=True))
    extra = {f"{prefix}_ref{reference}_l{i}" for i in range(6) if i != reference
             for prefix in ("delta_window", "delta_time", *(f"corr_{a}_w{r}" for a in "xy" for r in range(3)))} if windows else set()
    tags = ("", "_w0", "_w1", "_w2") if windows else ("",)
    extra.update(f"corr_{a}{tag}_adj{i}_l{i+1}" for a in "xy" for tag in tags for i in range(5))
    extra.update(f"corr_{a}{tag}_pair{i}_l{j}" for a in "xy" for tag in tags
                 for i in range(6) for j in range(i+2, 6) if reference not in (i, j))
    if {key.GetName() for key in source.GetListOfKeys()} != expected.keys() | extra | {"timeframes", "layer_quality", "raw_hits_per_tf", "pixel_mask_counts", "hot_channels"} | {f"raw_hits_per_tf_l{i}" for i in range(6)}:
        raise ValueError("Unexpected ROOT histogram inventory")
    for name, count in expected.items():
        hist = source.Get(name)
        if hist.ClassName() != "TH2D" or (count is not None and hist.GetEntries() != count):
            raise ValueError(f"Unexpected entries in {name}. Got {hist.GetEntries()}, expected {count}")
    return source, maps, correlations


def verify_board(source, geometry, output):
    quality = source.Get("timeframes")
    assert [quality.GetBinContent(i) for i in range(1, 7)] == [3, 1, 1, 0, 3, 0]
    layers = source.Get("layer_quality")
    assert layers.GetBinContent(3, 1) == 2  # Layer 2 has no raw hits in two TFs.
    assert layers.GetBinContent(3, 2) == 1  # Only one advertises missing coverage.
    assert [layers.GetBinContent(2, i) for i in (3, 4, 5)] == [1, 1, 1]
    children = [json.loads(line) for line in (output / "children.jsonl").read_text().splitlines()]
    assert {child["tfID"] for child in children} == {1}
    for coord, axis in ((1, "x"), (2, "y")):
        hist = source.Get(f"corr_{axis}_ref0_l1")
        pair = source.Get(f"corr_{axis}_pair1_l4")
        assert pair.GetEntries() == 1
        assert pair.GetBinContent(pair.FindBin(geometry.pixel_global(1, 0, 120, 30)[coord],
                                               geometry.pixel_global(4, 0, 120, 30)[coord])) == 1
        reference = geometry.pixel_global(0, 0, 120, 30)[coord]
        shifted = geometry.pixel_global(1, 0, 120, 30)[coord]
        nominal = Geometry().pixel_global(1, 0, 120, 30)[coord]
        assert hist.FindBin(reference, shifted) != hist.FindBin(reference, nominal)
        assert hist.GetBinContent(hist.FindBin(reference, shifted)) == 3


def compare_bins(one, four):
    for key in one.GetListOfKeys():
        a, b = one.Get(key.GetName()), four.Get(key.GetName())
        if key.GetName() == "hot_channels":
            expected = json.loads(str(a.GetString()))
            actual = (json.loads(str(b.GetString())) if b else
                      json.loads(str(four.Get("snapshot_metadata").GetString()))["hot_channels"])
            if "monitoring_mask" in expected and not b:
                actual["monitoring_mask"] = json.loads(str(four.Get("snapshot_metadata").GetString()))["monitoring_mask"]
            if expected != actual:
                raise ValueError("Hot channel counts differ")
            continue
        if a.GetEntries() != b.GetEntries() or any(
            a.GetBinContent(i) != b.GetBinContent(i) for i in range(a.GetNcells())
        ):
            raise ValueError(f"Worker counts differ in {key.GetName()}")


def render(source, names, columns, rows, output, *, show_shift=False):
    import ROOT

    ROOT.gROOT.SetBatch(True)
    ROOT.gStyle.SetOptStat(0)
    canvas = ROOT.TCanvas(output.stem, output.stem, 430 * columns, 350 * rows)
    canvas.Divide(columns, rows)
    overlays = []
    for pad, name in enumerate(names, 1):
        canvas.cd(pad)
        ROOT.gPad.SetRightMargin(.15)
        hist = source.Get(name)
        hist.SetTitle(name)
        points = ROOT.TGraph()
        for x in range(1, hist.GetNbinsX() + 1):
            for y in range(1, hist.GetNbinsY() + 1):
                if hist.GetBinContent(x, y):
                    points.AddPoint(hist.GetXaxis().GetBinCenter(x), hist.GetYaxis().GetBinCenter(y))
        if show_shift:
            coordinates = [get(i) for i in range(points.GetN())
                           for get in (points.GetPointX, points.GetPointY)]
            lo, hi = min(coordinates) - .75, max(coordinates) + .75
            hist.GetXaxis().SetRangeUser(lo, hi)
            hist.GetYaxis().SetRangeUser(lo, hi)
        hist.Draw("COLZ")
        if show_shift:
            diagonal = ROOT.TLine(lo, lo, hi, hi)
            diagonal.SetLineStyle(2)
            diagonal.Draw()
            overlays.append(diagonal)
        points.SetMarkerStyle(24)
        points.Draw("P SAME")
        overlays.append(points)
    canvas.SaveAs(str(output))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    build, output = args.build.resolve(), args.output.resolve()
    output.mkdir()
    config = Geometry().config
    config["updates"] = [{"1": {"translation_mm": [0, 0.75, -1.0], "rotation_vector_rad": [0, 0, 0]}}]
    geometry = Geometry(config, pose="corrected")
    compact = output / "shifted.xml"
    geometry.write_xml(compact, acts_metadata=True)
    board = []
    for threads in (1, 4):
        target = output / f"board-{threads}"
        board_run(build, target, compact, threads)
        source, maps, correlations = read_root(
            target / "monitoring.root", 0, [3, 5, 1, 1, 1, 1], [3, 1, 1, 1, 1] * 2)
        verify_board(source, geometry, target)
        board.append(source)
    compare_bins(*board)
    render(board[0], maps, 3, 2, output / "hit-maps.png")
    render(board[0], correlations, 5, 2, output / "correlations.png")
    render(board[0], ["corr_x_ref0_l1", "corr_y_ref0_l1"], 2, 1,
           output / "layer-1-shift.png", show_shift=True)
    print("Board-time: 6 hit maps, 10 correlations; repeated cells, no-child TFs, shift and quality verified")

    export = output / "mxcr"
    write_fixture(export, adjacent=True)
    nominal = []
    for threads in (1, 4):
        target = output / f"nominal-{threads}"
        run(export, target, build, threads=threads, audit_parent=False,
            extra_plugins=("dd4hep", "evaluator", "acts", "algorithms_init", "beam",
                           "MosaixSplitting", "MosaixChildAudit", "MosaixMonitoring"),
            eicrecon_env={"LD_LIBRARY_PATH": f"{build}:{os.environ.get('LD_LIBRARY_PATH', '')}"},
            extra_parameters=[*parameters(target, compact, 2),
                              "-PMosaixMonitoring:xBins=120", "-PMosaixMonitoring:yBins=100",
                              "-PMosaixMonitoring:xMin=-25", "-PMosaixMonitoring:yMax=35"])
        source, _, _ = read_root(target / "monitoring.root", 2, [5, 5, 5, 4, 4, 5],
                                 [None] * 10, windows=True)
        assert source.Get("timeframes").GetBinContent(1) == 5
        assert source.Get("timeframes").GetBinContent(2) == 1
        correlation = source.Get("corr_x_ref2_l0")
        assert correlation.GetEntries() > 0
        assert correlation.GetNbinsX() == 120 and correlation.GetXaxis().GetXmin() == -25
        hit_map = source.Get("hit_xy_l0")
        assert hit_map.GetNbinsY() == 100 and hit_map.GetYaxis().GetXmax() == 35
        # Layer-specific trigger origins straddle Window16 wrap in this fixture.
        for layer in (0, 1, 3, 4, 5):
            pairs = sum(len(pixels(tf, 2)) * len(pixels(tf, layer)) for tf in range(5))
            delta = source.Get(f"delta_window_ref2_l{layer}")
            assert delta.GetEntries() == delta.GetBinContent(delta.FindBin(layer % 2)) == pairs
            for radius in range(3):
                for axis in "xy":
                    hist = source.Get(f"corr_{axis}_w{radius}_ref2_l{layer}")
                    assert hist.GetEntries() == (pairs if layer % 2 <= radius else 0)
        nominal.append(source)
    compare_bins(*nominal)
    print("Nominal time: reference layer 2, ROOT readback and 1/4-worker bins verified")


if __name__ == "__main__":
    main()

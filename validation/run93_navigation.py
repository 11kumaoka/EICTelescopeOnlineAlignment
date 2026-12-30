"""Run 93: finite-surface tracking check and comparison with the prior measured replay."""
from collections import Counter
from pathlib import Path
import json
import shutil

from visualization.mosaix.attempts import AttemptVerifier

# The 6 clusters (8 pixels) belonging to the only seed in TF 8813, event 0.
# Identical in the original Run 93 and in the measured replay online-9gjky3e5.
PIXELS = [145380423631049, 74977319717065, 76076831344841, 12137653211337,
          49589734480073, 134243514720457, 190292837935305, 191392349563081]
# Only the 8 pixels associated with the 6 fitted clusters in TF 45148 / event 0.
# All were in window 7. Drop unrelated hits and shift the common time to window 0.
EDGE_PIXELS = [152278157885641, 100506622101705, 100510917069001, 55194717130953,
               30140405961, 34435373257, 42992656326857, 83584392243401]
REFERENCE = {6371: [4], 8813: [], 10631: [5]}


def _probe(folder, original, tf, pixels, name, backward=False):
    """Replay just the eight measured pixels at a common nominal time with no background.
    This isolated ETFB smoke test does not write to the measured MXTF run or its monitor.
    """
    from calibration.reconstruction.mosaix import reconstruct
    from validation.check_mosaix_closure import frame
    dest = (folder / name).resolve()
    dest.mkdir()
    shutil.copyfile(original / 'geometry.xml', dest / 'reconstruction.xml')
    payload = frame(0, [dict(cell_id=i) for i in pixels])
    stream = dest / 'input.jsonl'
    stream.write_text(json.dumps(payload, separators=(',', ':')) + '\nEOS 1\n')
    print(f'Checking 8 track pixels from TF {tf} in isolation, chi2 < 15...', flush=True)
    reconstruct(Path('build/step1').resolve(), Path('result/libalgorithms_tracking.so').resolve(),
                dest, stream, 1, 15, workers=1,
                extra=['-PMosaixSplitting:MosaixHitReconstruction:enableClustering=1',
                       '-PMosaixTimeframeSplitter:event_identification=time',
                       '-PMosaixTimeframeSplitter:min_track_hits=3',
                       '-PMosaixTimeframeSplitter:search_time_ns=50000',
                       '-PMosaixMille:versioned=1'])
    rows = [json.loads(line) for line in (dest/'tracks.jsonl').read_text().splitlines()]
    tracks = [t for r in rows for t in r['resolvedTracks']]
    if 'CKF: TryAllNavigator' not in (dest/'eicrecon.log').read_text(errors='replace'):
        raise RuntimeError(f'Cannot confirm the test navigator. Inspect {dest}')
    recovered = (len(rows) == 1 and rows[0]['measurements'] == 6 and len(tracks) == 1
                 and tracks[0]['measurements'] == 6 and tracks[0]['outliers'] == 0
                 and sorted(tracks[0]['hitIndices']) == list(range(6)))
    if backward:
        reverse = [a for row in rows for a in row["trackingDiagnostics"]["attempts"]
                   if a["direction"]=="backward"]
        if not any(a["status"] in ("accepted","duplicate") for a in reverse):
            raise RuntimeError(f"TF {tf} reverse CKF smoke test failed. Inspect {dest}")
    decisions = [d for r in rows for d in r['alignmentDecisions']]
    failures = [f for r in rows for f in r.get('derivativeFailures', [])]
    if len(failures) != decisions.count('nonFiniteDerivative'):
        raise RuntimeError(f'Missing derivative diagnostics in {dest}')
    summary = dict(source_tf=tf, recovered=recovered, tracks=tracks,
                   decisions=decisions, derivativeFailures=failures)
    (dest/'probe-summary.json').write_text(json.dumps(summary, indent=2, allow_nan=False))
    if recovered:
        print(f'Isolated TF {tf}: 6/6 measurements. Alignment:', decisions, failures, flush=True)
    else:
        print('WARNING: no unique six-plane track in the isolated probe. Inspect', dest, flush=True)


def probe(folder, original, backward=False):
    _probe(folder, original, 8813, PIXELS, 'navigation-probe', backward)
    _probe(folder, original, 45148, EDGE_PIXELS, 'derivative-probe')
    print('Starting measured stream. The two isolated probes are excluded from monitoring.', flush=True)


def compare(run, profile="navigation"):
    counts = Counter()
    diagnostics = Counter()
    examples = {}
    excluded = 0
    interrupted = None
    details = []
    positive = 0
    path = run/'tracks.jsonl'
    with path.open() as f, AttemptVerifier(path) as verifier:
        for line in f:
            record = json.loads(line)
            verifier.check(record, restore=True)
            tracks = record['resolvedTracks']
            decisions = record['alignmentDecisions']
            diag = record["trackingDiagnostics"]
            diagnostics["seeds"] += diag["seedCount"]
            for a in diag["attempts"]:
                diagnostics[a["direction"] + "/" + a["status"]] += 1
            for t,dec in zip(tracks,decisions):
                if t["outliers"] and dec=="accepted":
                    if profile not in ("recovery", "cold", "direct") or t["measurements"]!=5 or t["outliers"]!=1:
                        raise RuntimeError("Unexpected recovered alignment entry")
                    diagnostics["accepted_five_plus_one"] += 1
            excluded += decisions.count('nonFiniteDerivative')
            for failure in record.get('derivativeFailures', []):
                details.append(dict(tf=record['tfID'], event=record['eventID'], **failure))
            if (record['tfID'], record['eventID']) == (45148, 0):
                interrupted = decisions
            counts.update(t['measurements'] for t in tracks)
            positive += bool(tracks)
            tf = record['tfID']
            if tf in REFERENCE and record['eventID'] == 0:
                examples[tf] = dict(baseline=REFERENCE[tf], new=[t['measurements'] for t in tracks],
                                    used=[t['hitIndices'] for t in tracks],
                                    outliers=[list(zip(t['outlierIndices'], t['outlierChi2'])) for t in tracks])
    report = json.loads((run/'verification.json').read_text())
    same = (report['timeframes'] == 99994 and report['events'] == 58419
            and report['geometry_version'] == 0)
    summary = dict(profile=profile,diagnostics=dict(diagnostics),nonfinite_alignment_rejections=excluded, derivativeFailures=details, tf45148_event0_decisions=interrupted,
                   reference='online-9gjky3e5', reference_tracks=2103, reference_selected=202,
                   measured_tracks=sum(counts.values()), measured_selected=report['selected'],
                   events_with_tracks=positive, measurements_per_track=dict(counts),
                   examples=examples, same_counts_and_no_geometry_update=same,
                   timeframes=report['timeframes'], events=report['events'],
                   geometry_version=report['geometry_version'])
    print('Run 93 | resolved tracks: 2103 ->', sum(counts.values()),
          '| alignment: 202 ->', report['selected'], '| measurements:', dict(counts), flush=True)
    print("Invalid derivative exclusions (alignment only):", excluded,
          "| TF 45148 / Event 0:", interrupted, flush=True)
    for detail in details[:10]:
        print('Derivative failure:', detail, flush=True)
    for tf in REFERENCE:
        print('TF', tf, '/ Event 0:', examples.get(tf, 'not present'), flush=True)
    if not same:
        print('Input counts or Geometry version changed. Compare the same TF range at v0.', flush=True)
    with (run.parent.parent/'navigation-comparison.json').open('x') as f:
        json.dump(summary, f, indent=2)

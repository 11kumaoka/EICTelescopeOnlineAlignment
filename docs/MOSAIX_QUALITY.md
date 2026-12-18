# Conditional updates for six-layer MOSAIX simulation

Use the pinned image, builds and trusted run directories from
[manual approval](MOSAIX_MANUAL_ALIGNMENT.md). Rebuild TelescopeStreaming.
Without a quality policy the Timeslice source accepts only the existing
manual path. Keep the mailbox, jobs and inputs writable only by trusted
processes. SHA-256 detects changed artifacts but does not authenticate a writer.

## Replay

Run from /work in the pinned container (`bash environment/run.sh bash`).
Use a fresh output directory for each test. The preparation step expects the
saved Step 3 large and final runs and Step 4 holdout and pass1/v1 config.
Generate a third independent sample once.

```bash
mkdir -p result/step5c
sed "s/12345/824953/" simulation/config/mosaix_closure.json >result/step5c/evaluation.json
r=result/step5c/evaluation
python3 -B -m simulation.generate_beam --beam-profile result/step5c/evaluation.json --events 3600 --output-dir $r/beam
python3 -B -m simulation.mosaix_geant4 --seed 731483 --generated-beam $r/beam --output-dir $r/sim
python3 -B -m simulation.mosaix_digitization --geometry $r/sim/geometry.xml --input $r/sim/events.edm4hep.root --build build/digi --output-dir $r/digi
python3 -B -m validation.check_mosaix_quality --mode prepare
r=result/step5c
for mode in default limit failure auto; do
  python3 -B -m validation.check_mosaix_quality --mode "$mode" --output "$r/$mode"
done
python3 -B -m validation.check_mosaix_stale --run "$r/auto" --output "$r/stale"
python3 -B -m validation.evaluate_mosaix_quality --run "$r/auto" --output "$r/check"
python3 -B -m unittest validation.test_mosaix_quality
```

The driver starts the Timeslice source, Pede worker, quality worker and paced
sender independently. It saves the exact commands in replay.json and workers.json.
The default case denies status 1. The other cases opt in to the single simulation
warning below. The limit case lowers the cap to 0.0001 mm. The failure case points
only the holdout processes at missing plugins. The stale test changes an isolated
copy of the active snapshot during a real replay. The final evaluation uses
a third sample and a separate reversed-sign negative control without publication.

## Separate processes

For a custom run, use the manual simulation source and versioned Pede commands.
Supply the same policy file to the source and worker. Add
`-Ptelescope_zmq_source:mosaix_quality_policy="$r/policy.json"` to EICrecon.
Copy calibration/alignment/config/mosaix_quality.json before startup. Status 1
requires both `-Ptelescope_zmq_source:allow_simulation_warning=1` and setting
allowed_warning to exactly `Ended with warnings (bad measurements)` in the file.
Keep mosaix_simulation=1. The replay producer must record the SHA-256 of its
frozen training JSONL under key sha256 in $r/replay.json before sending data.
Start this additional worker after the mailbox opens.

```bash
i=/work/result/step5c/inputs
python3 -B -m calibration.alignment.mosaix_quality \
  --mailbox "$r/mailbox" --batches "$r/mille" --policy "$r/policy.json" \
  --training "$i/training.jsonl" --holdout "$i/holdout.jsonl" --base-config "$i/base.json"
```

Use one simulated primary per frame with consecutive indices and EOS. The
startup config must regenerate the exact reconstruction XML. The worker adds
the active cumulative translations and then the proposed increment. Both
replays use the same hashed hits, seed tracks, no ACTS material map and CKF
cut 15. No truth positions or refitted alignment parameters enter the decision.
The three samples use different generator and Geant4 seeds (inputs/samples.json).
The worker requires distinct runs and rejects even a possible shared six-layer
tile/pixel combination across any training and validation frames. This
conservative overlap test can reject coincidental matches.

## Default decision rules

Every check must pass, including for status 0. Process exit must be zero.
Check receipt and result provenance, eight unique Y/Z labels, finite estimates
and positive finite errors, full rank in the Pede log and profiled normal
matrix, at least 1000 selected tracks and at most 0.010 mm per component.
Recompute the solution from the binary and compare values and errors at
relative tolerance 1e-4 with an additional absolute 2e-8 mm for values.

* Use all resolved tracks for the inclusive comparison. Count outlier states
  separately from tracks rejected for outliers. Acceptance is selected/resolved.
  For the common sample require exactly one hit per layer and exactly one
  selected track in each reconstruction of the same TF, at least 800 pairs.
* Report global Y/Z measurement minus smoothed prediction in µm by layer,
  including population sigma and RMS. The bias statistic is the RMS of the
  twelve means. Inclusive bias and sum(chi²)/sum(NDF) must decrease. Pooled
  residual RMS may rise by at most 0.05 µm.
* Common bias reduction must exceed both 0.15 µm and three paired delete-one
  jackknife standard errors. Mean paired chi²/NDF reduction must exceed three
  standard errors. The projection of the new mean vector on the old one,
  divided by the old squared norm, must be at least -0.25 to limit overshoot.
* Use paired ratio influence functions clustered by primary, including empty
  frames. Require acceptance change minus 1.96 SE to be at least -0.015 and
  outlier count per resolved track change plus 1.96 SE to be at most 0.02.

These are configurable simulation thresholds for individual decisions.
Repeated tests on one holdout do not establish long-term error rates.
Reserve the third sample for independent evaluation.

## Monitoring

Read mailbox/jobs/vN-batch-B/result.json for the fit and quality/decision.json
under the same job for checking, rejected, stale or quality_approved. The
decision includes checks reached, failure reason, estimates, warning, hashes,
thresholds, before/after statistics and elapsed seconds. A missing check is
unevaluated. Directory creation claims a job once. An interrupted check
requires inspection and cannot authorize a candidate by itself.

The worker rechecks the parent after replay and immediately before exclusive
publication of parent-N.json. The source checks its own current version,
snapshot, policy and evidence at TF admission. Only mailbox/vM.json with
applied=true records actual application, first_sequence and applied_unix_ns.
Use quality_sha256 to join it to the decision. Automatic updates have
automatic_approval and holdout_validated true and manual_approval false.
No convergence logic or rollback is enabled.

## Reference run at 2 GeV

With 7200 training, 2400 holdout and 3600 final primaries the first
1000-record batch passed all 20 checks with status 1 under the explicit
simulation exception. The default policy rejected the same warning.
Two runs applied the same increment at different input sequences (2021 and
2351). Timings and batch membership depend on scheduling.

| Layer | Global Y ± error (µm) | Global Z ± error (µm) |
|---|---:|---:|
| 1 | -1.6626 ± 0.26977 | +3.7238 ± 0.24611 |
| 2 | +3.2873 ± 0.25661 | -0.92672 ± 0.23410 |
| 3 | -3.8541 ± 0.25661 | +2.5907 ± 0.23410 |
| 4 | +1.7766 ± 0.26977 | -2.2886 ± 0.24611 |

| Sample | Tracks | Bias RMS (µm) | Residual RMS (µm) | χ²/NDF |
|---|---:|---:|---:|---:|
| Holdout, resolved | 1745 → 1752 | 2.036 → 0.265 | 6.786 → 6.471 | 1.162 → 1.058 |
| Holdout, common | 1417 | 2.076 → 0.342 | 6.778 → 6.461 | 1.159 → 1.054 |
| Final, resolved | 2649 → 2659 | 2.112 → 0.317 | 6.915 → 6.610 | 1.207 → 1.103 |
| Final, common | 2123 | 2.203 → 0.368 | 6.912 → 6.562 | 1.206 → 1.088 |

Holdout acceptance changed from 83.954% to 83.961%, with 266 → 264 outlier
states. The lower acceptance-change bound was -0.769 percentage points.
Final acceptance changed from 82.71% to 83.49%, with 453 → 423 outlier states.
The reversed increment increased holdout bias RMS to 3.982 µm and reduced
acceptance by 4.117 percentage points. It failed five checks. See
check/residuals.csv for each layer and coordinate.

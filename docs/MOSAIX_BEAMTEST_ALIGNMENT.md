# Integrated MOSAIX beamtest replay

Use the pinned image via `bash environment/run.sh bash` from the beamtest
worktree. Run the commands below in /work. Use the aligned ACTS provider
and Mille installation described in [MOSAIX Mille](MOSAIX_MILLE.md).
The default clustering setting remains off. No dashboard changes are needed.

## Build and compare

```bash
b=build/step1
p=result/libalgorithms_tracking.so
cmake -S localDetEICrecon/experimental/telescope -B "$b" \
  -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=ON \
  -DTELESCOPE_BUILD_MOSAIX_SPLITTING=ON -DTELESCOPE_BUILD_MOSAIX_MONITORING=ON \
  -DTELESCOPE_BUILD_MILLE_PROBE=ON -DTELESCOPE_BUILD_STREAMING_SERIALIZATION=ON \
  -DTELESCOPE_BUILD_ZMQ_EVENT_SOURCE=ON -DTELESCOPE_BUILD_ZMQ_TRANSPORT=ON
cmake --build "$b" -j2
cmake --build "$b" --target MosaixRollbackTestSource -j2
ctest --test-dir "$b" --output-on-failure
r=$(mktemp -d result/integrated.XXXXXX)
f=result/hit-monitor.LWNZYY/measured/frames.jsonl
python3 -B -m validation.check_mosaix_clustering --build "$b" --aligned-provider "$p" \
  --measured "$f" --output "$r/clusters"
python3 -B -m validation.check_mosaix_integration --measured "$f" --output "$r/compare"
python3 -B -m validation.check_mosaix_track_monitoring --build "$b" --aligned-provider "$p" \
  --measured "$f" --output "$r/check"
python3 -B -m validation.check_mosaix_snapshots --build "$b" --aligned-provider "$p" --output "$r/snap"
```

The measured input is the saved four-plane sample documented in
[MOSAIX monitoring](MOSAIX_HIT_MONITORING.md). Its SHA-256 is checked by
the measured reader. An additional four-plane simulation produces resolved
tracks to test rejection even when the measurement sample has no tracks.

The cluster test uses six planes with column indices 120, 121, 120 per
plane in one window. The two distinct centers contribute equal weight.
All three RawHits remain associated. The dynamic case translates the
occupied layer 4 tile by +0.005 mm in global Y at TF 2. The static compact
uses the same layer displacement. Only tile 0 is populated in this fixture.
The tests require exact RecHits, associations, labels, counts and selection.
Double-valued fit and Mille fields use absolute tolerance 1e-10 and
relative tolerance 1e-13 for XML and runtime transform roundoff.

## Versioned monitoring

Prepare the frozen hits and independent evaluation pool as described in
[Lifecycle replay](MOSAIX_LIFECYCLE.md). The local merge replay has an
equivalent input directory under result/merge, with the training stream
regenerated from the 7200-primary Geant4 sample using seed 20261212.
The saved input root must contain inputs/{base.json,startup.xml,training.jsonl,
probes.jsonl,samples.json} and the manifest must resolve its evaluation files.

```bash
for n in 1 4; do
  python3 -B -m validation.check_mosaix_lifecycle --root result/merge --monitor \
    --workers "$n" --mode convergence --output "$r/converge$n"
  python3 -B -m validation.check_mosaix_lifecycle --root result/merge --monitor \
    --workers "$n" --mode rollback --output "$r/restore$n"
done
```

These are controlled simulation runs. The simulation-only status 1 exception
still requires the existing warning whitelist, independent solution and
paired quality checks. The rollback fixture is a separate test plugin.
For each run, verified.json compares the event journal and tracking audit
against the snapshot and ROOT summary, grouped by run and version. The
dashboard reports the mean of individual track χ²/NDF values and population
widths for biased global Y/Z residuals in µm. The paired quality worker
uses a separate population and its own metrics.

For browser tests return to the host, set r to the same relative output
directory, b and p as above, and configure Playwright and Chrome per the
monitoring guide. The last two arguments extend the existing Alignment
test to all five tabs and every online version.

```bash
legacy="$r/snap/live-4/snapshots"
node validation/check_mosaix_dashboard.cjs "$legacy" "$b" "$r/hit-web"
node validation/check_track_dashboard.cjs "$r/check" "$legacy" "$b" "$p" "$r/track-web"
bash environment/run.sh python3 -B -m validation.alignment_dashboard_fixture \
  "$r/check/six/snapshots-4" "$r/fixtures"
node validation/check_alignment_dashboard.cjs "$r/check" "$r/track-web/live/snapshots-4" \
  "$legacy" "$r/fixtures" "$r/online-web" "$r/converge4/snapshots" "$r/restore4/snapshots"
```

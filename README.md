# EIC Telescope Alignment

An offline research package for reconstructing and aligning a seven-plane
telescope with installed EICrecon/ACTS components and official Millepede-II.

```text
npsim / Geant4 → official EICrecon Digitization → immutable RawHits
→ EICrecon/ACTS Track Fitting → official Mille Binary / Pede → Geometry Correction
→ fresh reconstruction of the same RawHits → Controller and ROOT validation
```

The public example is a 1 GeV electron beam along Global +X. Five SiMAPS planes
provide two-dimensional tracking measurements; MPGD and AC-LGAD planes remain
part of the physical Geometry. The current alignment scopes select Global Y
and, where configured, all three rotation components on SiMAPS L1/L2/L3.
This is a bounded research workflow, not a real-time calibration service.

## MOSAIX beam-test operation

Use the [configurable MOSAIX run guide](docs/MOSAIX_RUN.md) for MXCR replay,
live input and iterative track-set alignment. Start with
`bash run.sh --config configs/run93.json --check` to reproduce the Run 93
settings. For another run with the same KEK wiring, use
`bash run.sh --config configs/kek_december.json --run NUMBER --check`.
For a new setup with four to seven layers, use the [example configurations](configs/examples) and check the readout and tracking layers in the run guide.

For saved data, see the [offline alignment study](studies/offline_alignment/README.md).
Use `--debug` for a replayable capture. Normal runs release verified MXTF segments.

For five active planes with Plane 5 physically installed but not read out, see
[Five-layer MXTF and alignment setup](docs/MOSAIX_FIVE_LAYER.md).

## Quick Start

Use Docker from this checkout's root. The launcher selects a pinned
`linux/amd64` image and mounts this checkout at `/work`. Start with unused
`external/`, build and result paths:

```bash
unset TESTBENCH_CONTAINER
bash environment/run.sh python3 -B environment/setup_dependencies.py
bash environment/run.sh cmake -S /work/localDetEICrecon/experimental/telescope \
  -B /work/build/telescope -DCMAKE_BUILD_TYPE=Release \
  -DTELESCOPE_BUILD_MILLE_PROBE=ON
bash environment/run.sh cmake --build /work/build/telescope -j2
bash environment/run.sh python3 -B -m calibration.workflow run \
  --config calibration/config/workflow_smoke.json \
  --output-dir result/calibration_smoke --build build/telescope \
  --validation-mode diagnostic
```

This generates 64 new Geant4 events with seed `2026102511` and an L1 Global Y
displacement of +0.080 mm. No private dataset is needed. The output directory
must not exist. Read `result/calibration_smoke/report/summary.json`,
`report/report.md`, `report/diagnostics.root` and `run_manifest.json`.

Dependency setup uses the pinned official sources and one Fortran compiler for
Mille/Pede. CMake and runtime share `MILLEPEDE_PREFIX`; a fresh clone defaults to
`external/install`. See [dependency selection](docs/QUICKSTART.md#environment-and-build)
for replacing an installation without overwriting existing dependencies.

Technical completion, convergence and physics quality are separate report
fields. The example intentionally uses offline `diagnostic` policy: recognized
high-chi2 Pede advisories remain visible and suggested error scaling is never
applied. Integrity, observability and physical Geometry checks remain mandatory.
Candidates remain unapproved and are never activated automatically.

## MOSAIX beamtest

Start with the [MOSAIX Testbeam installation and streaming guide](docs/MOSAIX_TESTBEAM.md)
for both synchronization modes, the independent processes, automatic alignment,
[standard PODIO ROOT output](docs/MOSAIX_PODIO.md) and worker comparisons.

Use the [integrated beamtest runbook](docs/MOSAIX_BEAMTEST_REPLAYER.md)
for six-layer Geometry, KEK beam simulation, MXCR replay and parent TF
validation in EICrecon. For an existing export, see the
[Timeslice input guide](mosaixReplayer/docs/eicrecon-parent.md).
The [beamtest monitoring guide](docs/MOSAIX_HIT_MONITORING.md#beamtest-quick-start)
covers four-plane measured MXTF replay, six-plane simulated ACTS tracking,
ROOT snapshots and all seven tabs of the local dashboard.

## KEK Simulation Timeframe

固定環境と上記のビルドを使用する。既存の 7 層 Geometry の準備と各段階の詳細は
[実行手順](docs/SIMULATION_TIMEFRAMES.md) を参照。次の例では新しい出力名を使用する。

```bash
d="result/tf_$(date +%Y%m%d_%H%M%S)"
bash environment/run.sh python3 -B -m geometry.prepare --initialize-metadata --output-dir "${d}_geo"
bash environment/run.sh python3 -B -m simulation.generate_beam --events 128 \
  --beam-profile simulation/config/kek_pfar_dec2026.json --output-dir "${d}_gen"
bash environment/run.sh python3 -B -m simulation.geant4 --beam generated --seed 12345 \
  --generated-beam "${d}_gen" --geometry "${d}_geo/nominal.xml" --build build/telescope --output-dir "${d}_g4"
bash environment/run.sh python3 -B -m simulation.timeframe_composer \
  --input "${d}_g4/transport/events.edm4hep.root" --geometry "${d}_g4/simulation.xml" \
  --beam-profile "${d}_gen/beam_profile.json" --config simulation/config/svt_timeframe_arrival.json --output-dir "${d}_composer"
bash environment/run.sh python3 -B -m simulation.timeframe_response \
  --input "${d}_composer/sim_timeframes.root" --geometry "${d}_g4/simulation.xml" --output-dir "${d}_response"
bash environment/run.sh python3 -B -m simulation.timeframe_export \
  --input "${d}_response/digitized_timeframes.root" --acquisition "${d}_response/acquisition.json" --output-dir "${d}_export"
```

中間結果は生成 HepMC3、粒子イベント ROOT、Composer ROOT、Digitized ROOT。観測 export は
`manifest.json` と source 別の JSONL。 [入出力契約](docs/SIMULATION_TIMEFRAME_CONTRACT.md) · [検証記録](docs/SIMULATION_TIMEFRAME_STATUS.md)

## Documentation

| Guide | Purpose |
| --- | --- |
| [Quick Start](docs/QUICKSTART.md) | Environment, independent stages, output inspection and troubleshooting |
| [Architecture](docs/ARCHITECTURE.md) | Actual official components, local adapters and dependency flow |
| [Configuration](docs/CONFIGURATION.md) | Geometry, beam, supported parameters and Controller policy |
| [Validation](docs/VALIDATION.md) | Executed checks, scientific interpretation and reference-data boundaries |
| [Provenance](docs/PROVENANCE.md) | Curated source origin and retained/excluded inventories |
| [Statistics study](studies/alignment_statistics/README.md) | Reproduce the 12,000-event/28-cohort methodology with new data |
| [Linearized diagnostics](docs/LINEARIZED_DIAGNOSTICS.md) | Offline 18-parameter estimates, 42-parameter information rank and ROOT plots; no operational alignment-mode extension |
| [Streaming serialization](streaming/serialization/README.md) | JANA/ZeroMQ-independent PODIO RawHit FlatBuffers schema, exact round trip and benchmark |
| [Streaming ZeroMQ transport](streaming/zeromq/README.md) | Multi-event ROOT sender, acknowledged ZeroMQ transport, and JANA event source |
| [Mille record streaming](streaming/mille/README.md) | Shared file/ZeroMQ Mille output boundary, durable Collector, Controller gate and current limitations |

Simulation and Digitization live under `simulation/`. Calibration coordinates
Reconstruction (`calibration/reconstruction/`), Alignment (`calibration/alignment/`)
and Geometry Correction (`geometry/`). The C++ EICrecon plugins remain together
under `localDetEICrecon/experimental/telescope/`; their source is not duplicated.
`validation/` contains verification programs and independent scientific fixtures,
not modules imported by the production Calibration workflow.

Generated `result/`, `results/`, `build/` and `external/` contents stay outside
Git. Historical research data remain in their original repositories.
See the [migration map](docs/STRUCTURE_MIGRATION.md) for every moved file.

Geant4 transports through configured material. ACTS fitting is zero-field and
material-free; same-data convergence does not validate material-aware physics
performance, bias or uncertainty coverage.

No project-wide license has been assigned. Review
[third-party notices](THIRD_PARTY_NOTICES.md) and the
[rights inventory](docs/RELEASE_RIGHTS.md) before distribution or publication.

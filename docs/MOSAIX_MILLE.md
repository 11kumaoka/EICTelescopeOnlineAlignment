# MOSAIX six-plane Mille output

For configurable layer rotations, see [MOSAIX rotation configuration and validation](MOSAIX_ROTATIONS.md).
The Y/Z labels described below are the default.

Build the [splitting and streaming targets](MOSAIX_TIMEFRAME_SPLITTING.md)
with `-DTELESCOPE_BUILD_MILLE_PROBE=ON` and a Mille installation selected by
`research_common.prefix()`. The pinned image needs a ROOT 6.38 build of Mille. Build target `MosaixMille` in the same directory.
Use the [aligned ACTS provider](ONLINE_ALIGNMENT_CHECKPOINT.md#実-eicrecon-への接続)
with `LD_PRELOAD`. Load the `MosaixMille` plugin alongside `MosaixTracking`,
set `-Pmosaix_seed_tracks=1 -PMosaixSplitting:eventAlignment=1 -Pacts:MaterialMap=`
and `-PMosaixMille:output=/path/to/new-directory`. The source must supply
a snapshot assignment on every Timeslice. The parent directory must exist.

The PhysicsEvent processor requests `MosaixAlignmentActsTracks`,
`MosaixAlignmentActsStates`, `MosaixMeasurements` and `TelescopeAlignment`.
This triggers selection even with no Tracking Audit. Each track produces one
double-precision record in `v<VERSION>.bin`, in six pairs of loc0/loc1 rows
ordered by layer. An empty selection produces only a journal entry.
Use `events.jsonl` to associate the zero-based record number within a version
with run, TF, child and selected track index. Worker scheduling can reorder
records. Compare by identity, and keep versions separate. Only use outputs
from a successful EICrecon run.

`surfaces.json` lists the 72 DD4hep placement IDs, ACTS surface IDs, layers,
tiles and labels. L0 and L5 contribute local constraints only. For L1–L4,
all 12 tiles share labels 800002 + 100 × layer (global Y) and
800003 + 100 × layer (global Z). Both translations are in mm.

The reference is the smoothed L0 state. Its four local increments are
loc0, loc1 (mm), phi and theta (rad). The model uses zero magnetic field
and no assigned ACTS material. It rejects field at reference or target,
assigned material, and propagation coupling q/p or time into the readout.
These checks are specific to the field-free telescope. Geant4 transport can
still scatter the simulated particle. The equation is measured minus predicted
equals the prediction Jacobians times the local and global increments.
The inverse Cholesky factor of the original Measurement2D covariance
multiplies the residual and both Jacobians, giving unit errors in the file.
Set `-PMosaixMille:diagnostics=1` for the unwhitened equations and transforms.

## Integration check

Use the four-shot [simulation and digitization procedure](MOSAIX_TIMEFRAME_SPLITTING.md#six-plane-alignment-selection)
for tile0 and repeat digitization on tile11. Inside the pinned runtime, run

```bash
python3 -B -m validation.check_mosaix_mille --build build/mosaix-splitting \
  --provider "$provider" --tile0 result/digi/digitization_qa.json \
  --tile11 result/digi11/digitization_qa.json --output result/mosaix-mille
```

Repeat with `--nominal` and a different output directory to keep version 0
throughout both simulated tile runs. For each input, a separate selection-only
job with Tracking Audit establishes the expected accepted tracks. The 1 and 4
worker Mille jobs both run with Tracking Audit disabled.

This replays pixel addresses with deterministic MXCR timing. Each tile run
adds a five-layer negative control. The additional synthetic fixture keeps
two fits in one child by raising the shared-hit limit for that run only.
The source shifts the illuminated L4 sensor by 0.005 mm in Y at sequence 2
to test snapshot handling. This input perturbation is independent of the
layer-wide labels. The check reads every binary row, reverses whitening,
and compares ACTS predictions and derivatives to independent ray/plane
intersections at two step sizes. It does not run Pede.

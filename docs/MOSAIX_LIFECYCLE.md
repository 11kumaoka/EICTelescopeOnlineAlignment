# MOSAIX simulation convergence and rollback

## Operation

Start with [the quality replay](MOSAIX_QUALITY.md), including the pinned
container, plugin build and aligned tracking provider. Keep independent run
directories on a trusted filesystem supporting atomic replacement, exclusive
links and file locking. The immutable startup compact and every version's
complete absolute overrides stay in the source process. The versioned writer
also records each of the 72 ACTS 4x4 transforms in mille/vN.surfaces.json.

To opt in, extend the Step 5c-1 simulation policy with two keys before opening
EICrecon. Use the contents of calibration/alignment/config/mosaix_lifecycle.json
as `lifecycle` and the array produced by prepare as `samples`. The existing
quality policy SHA-256 pins both. Leave the two separate warning permissions
disabled unless running the specific bad-measurements simulation test.
Use exactly one lifecycle worker instead of the standalone quality worker.
The independent Pede worker, mailbox and source parameters remain as in
Step 5c-1. Use absolute paths shared by all processes.

```bash
i=/work/result/step5c2/inputs
python3 -B -m calibration.alignment.mosaix_lifecycle \
  --mailbox "$r/mailbox" --batches "$r/mille" --policy "$r/policy.json" \
  --training "$i/training.jsonl" --base-config "$i/base.json"
```

Each manifest entry names a role (quality, convergence or post), a unique
run, an absolute JSONL path, SHA-256, generator seeds, digitization hash and
a half-open primary range. Training and all evaluation samples must have
separate run IDs. The worker rejects shared six-layer pixel combinations,
including matches within multi-hit frames. Before reconstruction it reserves
each sample once in used-HASH.json. Failed attempts also consume the sample.
When a role runs out, monitoring reports insufficient_statistics and the
worker cannot authorize a transition requiring that role. Size the pool
before starting the run. The simulation replay uses the same frozen inputs
across different worker-count tests for comparison.

## Decisions

For candidate approval all [existing quality checks](MOSAIX_QUALITY.md)
remain mandatory. A failed fit, stale parent or rejected warning cannot
establish convergence. For each eligible candidate lacking significant
bias and chi² improvement, evaluate the following conditions on the quality
sample and again on a fresh convergence sample.

* Require at least 1000 unique common six-hit tracks, paired bias RMS SE
  at most 0.12 µm and paired chi²/NDF SE at most 0.004.
* Every Pede error must be at most 0.4 µm. Require the absolute increment
  plus 1.96 formal errors to be at most 2.5 µm per component.
* Require current RMS of the twelve layer/axis residual means at most
  0.65 µm and chi²/NDF at most 1.25 on both resolved and common tracks.
* Neither gain passes its improvement test. The upper bounds (gain plus
  1.96 paired SE) must also be at most 0.40 µm and 0.010 respectively.

Two consecutive qualifying batches on the same snapshot enter converged.
The no_gain counter and consecutive precise confirmations are separate.
These are simulation tolerances for paired comparisons, not a joint
confidence interval on the alignment parameters. Scattering remains absent
from the deterministic fit. The procedure does not guarantee long-run
sequential error rates.

After application the worker reconstructs a fresh post sample twice, using
the absolute parent and applied geometry on identical hits. Post comparisons
use the same count and bias precision limits and a chi²/NDF SE limit of 0.010.
The new version must independently pass the physics checks before further
updates. An uncertain result consumes another unused post sample. For
rollback require adequate precision and one of these losses.

* Paired bias RMS or chi²/NDF loss minus 3 SE exceeds 0.15 µm or 0.005,
  respectively, and the inclusive quantity worsens too.
* Acceptance loss minus 3 SE exceeds 0.015 or outlier count per resolved
  track increase minus 3 SE exceeds 0.02.

All comparisons use the configured limits. The worker can restore only the
confirmed parent. For the initial transition v0 can qualify through the
paired baseline meeting the absolute targets. With no verified restore
point, degraded blocks further updates. The source validates the rollback
report digest, lineage, policy, saved snapshot and prior confirmation, then
schedules the stored transforms at the next parent TF as a fresh version.
The immutable assignments of accepted TFs are unchanged. The restored
version inherits the confirmed geometry. No inverse fit is computed.

## Monitoring and resume

Read mailbox/lifecycle.json and the state-*.json history for collecting,
fitting, validating, improving, insufficient_statistics,
no_significant_improvement, converged, degraded, rolled_back and failures.
The post-vN-*/assessment.json files retain individual attempts and
post-vN.json records the final decision or inherited confirmation.
For actual admission use vN.json with rollback_sequence, rollback_unix_ns,
parent_version and restore_version. Track collection, batches and the
independent fit worker continue while automatic approval is paused.
To explicitly resume after convergence or recovery, publish a matching
one-use request from /work. Sealed batches accumulated during the pause
are skipped. The next complete batch can enter validation.

```bash
python3 -B - "$r/mailbox" <<'PY'
from pathlib import Path
import sys
from calibration.alignment.mosaix_approval import read, publish
box = Path(sys.argv[1])
active = read(box/'active.json')
v = active['version']
publish(box/f'resume-v{v}.json', dict(version=v, snapshot_sha256=active['snapshot_sha256']), exclusive=True)
PY
```

## Pinned replay

Use fresh output directories. Reuse the saved Step 5c-1 startup XML, base
config and training hits, plus Step 3 large digitization for the repeated
probe test. In /work run the following commands.

```bash
cmake -S localDetEICrecon/experimental/telescope -B build/step1
cmake --build build/step1 --target TelescopeStreaming MosaixMille MosaixRollbackTestSource TelescopeZmqEventSourceTest -j2
mkdir -p result/step5c2
sed "s/12345/538144/" simulation/config/mosaix_closure.json >result/step5c2/evaluation.json
r=result/step5c2/evaluation
python3 -B -m simulation.generate_beam --beam-profile result/step5c2/evaluation.json --events 14400 --output-dir $r/beam
python3 -B -m simulation.mosaix_geant4 --seed 751993 --generated-beam $r/beam --output-dir $r/sim
python3 -B -m simulation.mosaix_digitization --geometry $r/sim/geometry.xml --input $r/sim/events.edm4hep.root --build build/digi --output-dir $r/digi
mkdir -p result/step5c2
sed "s/12345/168274/" simulation/config/mosaix_closure.json >result/step5c2/second.json
r=result/step5c2/second
python3 -B -m simulation.generate_beam --beam-profile result/step5c2/second.json --events 9600 --output-dir $r/beam
python3 -B -m simulation.mosaix_geant4 --seed 952951 --generated-beam $r/beam --output-dir $r/sim
python3 -B -m simulation.mosaix_digitization --geometry $r/sim/geometry.xml --input $r/sim/events.edm4hep.root --build build/digi --output-dir $r/digi
r=result/step5c2
python3 -B -m validation.check_mosaix_lifecycle --mode prepare
python3 -B -m validation.check_mosaix_lifecycle --mode convergence --workers 1 --short-post --output "$r/c1"
python3 -B -m validation.check_mosaix_lifecycle --mode convergence --workers 4 --output "$r/c4"
for n in 1 4; do
  python3 -B -m validation.check_mosaix_lifecycle --mode rollback --workers "$n" --output "$r/rb$n"
done
python3 -B -m unittest validation.test_mosaix_lifecycle
```

The driver controls sender boundaries to make transitions reproducible.
It never restarts EICrecon. The short-post test substitutes 700 independent
primaries for the first post attempt and tests resume after convergence.
Only the EXCLUDE_FROM_ALL test plugin contains the displacement fixture.
After v1 passes the real post check it shifts layer 2 by +0.006 mm in Y
on all 12 tiles at TF 3100. No faulty Pede candidate is approved. The
production plugin lacks this code. Two 400-frame probe windows beginning
at 2600 and 6000 repeat identical hits. Compare the full tracking audit
except TF ID, all 72 transforms, admission boundaries and record identities.
A replay of the stale rollback at TF 5500 must be rejected. No dashboard
or long-duration deployment changes are included.

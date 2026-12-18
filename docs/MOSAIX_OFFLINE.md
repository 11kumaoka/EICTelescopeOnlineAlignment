# MOSAIX offline geometry corrections

Use the pinned image and the builds from [closure](MOSAIX_CLOSURE.md).
The commands below use the saved 7200-primary, 2 GeV, CKF cut 15 closure
directory. Set `fits` to the directory containing closure.json. Use new
directories for simulation and reconstruction.

```bash
fits=result/step3/final
r=result/step4
mkdir -p "$r"
cmake -S validation/mosaix_geometry -B build/geom4 -DCMAKE_BUILD_TYPE=Release
cmake --build build/geom4 --target MosaixGeometryAudit -j2
sed 's/12345/673921/' simulation/config/mosaix_closure.json > "$r/holdout.json"
h=$r/holdout
python3 -B -m simulation.generate_beam --beam-profile "$r/holdout.json" \
  --events 7200 --output-dir "$h/beam"
python3 -B -m simulation.mosaix_geant4 --seed 486721 --generated-beam "$h/beam" --output-dir "$h/sim"
python3 -B -m simulation.mosaix_digitization --geometry "$h/sim/geometry.xml" \
  --input "$h/sim/events.edm4hep.root" --build build/digi --output-dir "$h/digi"
python3 -B -u -m validation.check_mosaix_offline --build build/step1 \
  --provider result/libalgorithms_tracking.so --step3 "$fits" \
  --geometry-tool build/geom4/MosaixGeometryAudit \
  --holdout "$h/digi/digitization_qa.json" --output "$r/pass1"
python3 -B -m validation.evaluate_mosaix_offline --step3 "$fits" --run "$r/pass1"
```

## Version boundary

The combined Step 3 reconstruction is v0. Apply the signed parameter column
from its millepede.res directly in mm to obtain v1. Labels 800000 + 100L + 2
and + 3 translate all tiles of layer L along global Y and Z respectively.
Only layers 1 through 4 are allowed. Append each translation to the preceding
geometry configuration. The nominal geometry enters the comparison only.
Check the parent compact and binary hashes, the independent rank and eigenvalues,
the Pede log, exit code, labels, finite parameters and positive errors.
Status 1 requires explicit offline opt-in. Keep the logs for review.

Run four-worker EICrecon separately for each compact. AlignmentService starts
with local version 0 for each process. The offline lineage in versions.json
links the source and new XML hashes, result hash, increments, uncertainties
and cumulative translations. Each job reads its immutable startup geometry.
Run synchronous Pede on training v1 and v2 to obtain v2 and v3. Freeze all
versions before holdout replay. Never solve for globals on holdout.
No update is published to a running service.

## Reading the results

* positions.csv lists tile centers and layer averages in mm plus displacements
  from simulation in µm. Each surfaces.json records the DD4hep and ACTS audit.
* residuals.csv reports measured minus smoothed residuals including the fitted
  hit, rotated into global Y and Z. Sigma is the population standard deviation.
  RMS includes the mean. Groups cover every resolved track, every selected
  track, and a matched subset. Matching requires exactly one input hit per
  layer and one selected track in the same primary frame in all five jobs.
* metrics.json gives selected / resolved, counts, the RMS of the twelve
  layer-axis means, and the pooled residual RMS. ACTS uses summed chi-square
  divided by summed stored NDF (12 for six hits). The line diagnostic profiles
  only four local parameters with the original measurement errors, giving
  eight degrees of freedom per selected track. Paired standard errors use
  the sample variance of within-frame differences against v0.
* The global fit and paired diagnostics have different denominators and cuts.
  With deterministic transport, scattering can inflate chi-square and make
  formal errors optimistic. Before online use, define warning and sample-size
  criteria, uncertainty calibration, validation and rollback policy.

## Reference run from a7a9b5e

Each sample contains 7200 simulated primaries. The two bias columns give the
RMS of layer-axis means in µm for all resolved tracks and matched tracks.
The ACTS ratio includes all resolved tracks. The line ratio uses matched tracks.
Outliers counts outlier states on resolved tracks.

| Sample | Version | Resolved | Selected | Rate | Outliers | All bias | Common bias | ACTS χ²/NDF | Common line χ²/NDF |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| training | nominal | 5311 | 4466 | 84.09% | 801 | 0.090 | 0.102 | 1.0792 | 1.5894 |
| training | v0 | 5294 | 4407 | 83.25% | 861 | 2.079 | 2.153 | 1.1813 | 1.7626 |
| training | v1 | 5312 | 4466 | 84.07% | 802 | 0.063 | 0.055 | 1.0790 | 1.5891 |
| training | v2 | 5311 | 4468 | 84.13% | 799 | 0.039 | 0.058 | 1.0788 | 1.5891 |
| training | v3 | 5311 | 4468 | 84.13% | 797 | 0.035 | 0.056 | 1.0792 | 1.5891 |
| holdout | nominal | 5402 | 4506 | 83.41% | 856 | 0.053 | 0.091 | 1.0732 | 1.5904 |
| holdout | v0 | 5370 | 4477 | 83.37% | 879 | 2.050 | 2.093 | 1.1789 | 1.7546 |
| holdout | v1 | 5398 | 4510 | 83.55% | 854 | 0.112 | 0.136 | 1.0728 | 1.5908 |
| holdout | v2 | 5398 | 4506 | 83.48% | 855 | 0.110 | 0.156 | 1.0718 | 1.5910 |
| holdout | v3 | 5398 | 4505 | 83.46% | 855 | 0.101 | 0.149 | 1.0718 | 1.5909 |

All three fits have rank 8 and process exit 0. Pede status 1
(`bad measurements`) accompanied fit χ²/NDF of 1.6108, 1.6287 and 1.6284
with suggested uncertainty factors 1.27, 1.28 and 1.28. No scaling was used.
The RMS over eight residual position offsets fell from 2.7157 µm to
0.2300, 0.2021 and 0.1869 µm. The following are the actual increments and
cumulative translations in µm. The result reader uses mm throughout.

| Label | Axis | Step 1 | Step 2 | Step 3 | Cumulative | Final offset |
|---:|---|---:|---:|---:|---:|---:|
| 800102 | L1 Y | -1.95550 | +0.08517 | +0.00914 | -1.86120 | +0.13880 |
| 800103 | L1 Z | +3.32280 | -0.04707 | -0.02620 | +3.24953 | +0.24953 |
| 800202 | L2 Y | +3.09930 | +0.09878 | -0.00723 | +3.19086 | +0.19086 |
| 800203 | L2 Z | -1.50540 | -0.12480 | -0.04766 | -1.67786 | +0.32214 |
| 800302 | L3 Y | -3.90280 | -0.06557 | -0.00817 | -3.97654 | +0.02346 |
| 800303 | L3 Z | +2.07170 | -0.07823 | -0.05027 | +1.94320 | -0.05680 |
| 800402 | L4 Y | +2.12110 | +0.11171 | -0.01951 | +2.21331 | +0.21330 |
| 800403 | L4 Z | -2.81780 | -0.23438 | -0.03907 | -3.09125 | -0.09125 |

The matched subsets contain 4248 training and 4324 holdout tracks.
On holdout the paired v1 minus v0 line χ²/NDF was −0.16372 ± 0.00463
(standard error). The corresponding v3 change was −0.16363 ± 0.00473.
The independent data demonstrate the first correction's benefit. Later
iterations have no clear additional benefit on those same tracks.

# MOSAIX offline Pede closure

Start in /work inside the pinned image with the [MOSAIX Mille build](MOSAIX_MILLE.md),
the patched ACTS provider and the matching ROOT 6.38 Mille installation.
Set `b` to the plugin build, `digi` to the MOSAIX digitization build and
`provider` to the aligned libalgorithms_tracking.so. Use a fresh result directory.

```bash
r=result/mosaix-closure
python3 -B -m simulation.generate_beam --beam-profile simulation/config/mosaix_closure.json \
  --events 7200 --output-dir "$r/beam"
python3 -B -m simulation.mosaix_geant4 --generated-beam "$r/beam" --output-dir "$r/sim"
python3 -B -m simulation.mosaix_digitization --geometry "$r/sim/geometry.xml" \
  --input "$r/sim/events.edm4hep.root" --build "$digi" --output-dir "$r/digi"
python3 -B -m validation.check_mosaix_closure --build "$b" --provider "$provider" \
  --digitization "$r/digi/digitization_qa.json" --output "$r/fits"
python3 -B -m validation.check_mosaix_matched --build "$b" --closure "$r/fits"
```

For the initial sample use 1800 primaries. The larger run with the same seeds
includes those events. The beam is a synthetic 2 GeV electron distribution
centered on the positive-Z tile row with a 1 mrad angular spread.
For a scattering control change only momentum_gev to 10 and regenerate in a
new directory. To check selection sensitivity, rerun the closure with
`--cut 60` and a new output path on the same saved 2 GeV input. This changes
the CKF measurement compatibility cut for that run. The default is 15.

## Sign and geometry

Geant4 and digitization use nominal placements. Only the reconstruction
compact changes. Global translations are shared by all 12 tiles of a layer.
The input is the saved digitized pixel addresses, one nominal-window TF per
primary, including empty events. Signal is binary. The four jobs replay the
same hashed stream, with four workers, a startup snapshot and no version
change. No fit feeds back into reconstruction.

| Case | Reconstruction minus simulation in µm, ordered (Y, Z) |
|---|---|
| nominal | zero on all planes |
| y | L2 (+3, 0) |
| z | L2 (0, −3) |
| combined | L1 (+2, −3), L2 (−3, +2), L3 (+4, −2), L4 (−2, +3) |

The expected correction is simulation minus reconstruction. L0 and L5 are
fixed. Labels 800002 + 100 × layer and 800003 + 100 × layer represent Y
and Z in mm. The new compact is constructed from nominal for every case.

## Reading the results

Each case contains a standalone pede directory. Run `pede pede.txt` there
with the matching runtime in a fresh copy containing pede.txt and mille.dat.
The job uses the SVT inversion steering and the shared result reader.
`parameters.csv` and `closure.json` report mm. Acceptance divides accepted
by resolved tracks. Yield divides accepted tracks by simulated particles.
The tracking audit supplies the reason counts. No chi-squared cut is applied
in the alignment selection.

The independent solution profiles four local parameters per track by QR.
Rank, eigenvalues and the inverse information use only the data. Pede uses
a 1 mm pre-sigma. The validation checks that the solution and errors agree
within printed precision for these high-statistics samples. The reported
chi-squared has 8N − 8 degrees of freedom. Inspect millepede.end and the
iteration table even when the executable returns zero. Status 1 is a warning.

`formal_p` tests all eight expected values jointly using the data-only
covariance. `robust_p` uses an asymptotic sandwich covariance from the outer
products of profiled scores clustered by primary. This allows excess scatter
and correlations within a primary. It cannot remove selection bias. The
paired response subtracts the nominal fit and estimates its uncertainty
using differences of influence vectors on the union of primaries. The
pairwise matched response uses independent fits to the intersection of
unambiguous tracks in each pair of cases.

The additional matched check copies whole binary records from the intersection
of **all four** cases with one raw pixel per layer and one accepted track.
It runs Pede again and checks differential response within 1 nm. This isolates
the sign and scale of the linearized translations. Common statistical offsets
cancel, so the differential tolerance does not measure absolute accuracy.

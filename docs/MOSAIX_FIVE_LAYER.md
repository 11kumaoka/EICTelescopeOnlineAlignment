# Five active MOSAIX planes (installed Plane 5 is not read out)

The physical DD4hep/ACTS geometry still contains planes 0–5 (72 tiles).
The readout uses physical planes 0–4 and MXTF active_layer_mask=31 (0x1f).
Do not edit tile geometry, renumber planes, send an artificial empty plane 5,
or wait for its Trigger/Heartbeat/progress. Legacy ETFB requires six planes;
use MXTF. Both periodic-trigger and hit-correlation use the same active list.

## Apply to an existing working run configuration

Keep the original endpoint, GTA map, active GTA and zero suppression settings
for planes 0–4. In the pinned EIC container, from `/work`, convert existing
receiver and optional file Replayer manifests (output directory must not exist):

```sh
python3 -B -m mosaixReplayer.five_layer_config \
  --input-config "$OLD_INPUT" --send-config "$OLD_SEND" \
  --output-dir result/five-layer-config
```

`OLD_INPUT` and `OLD_SEND` are the actual existing manifest paths, not new port
assignments. For live DAQ omit `--send-config`. Use the resulting `input.json`
with the existing `mosaixReplayer.direct_mxcr_zmq --input-config` command and
`send.json` with the existing `mosaixReplayer.mxcr_filesink send` command. The
helper retains physical IDs and resolves original file paths inside the same
filesystem; run it inside Docker if Docker consumes the resulting manifests.
For live streams supply only the five active input endpoints. No wire-schema
change is required. Leave the existing reference layer 0 and integration time
unchanged. Do not start the sixth replayer or pass its endpoint to the builder.

## Optional hardware Plane 00/01 exchange

If the streams from hardware Plane 00 and Plane 01 were assigned to the wrong
physical sensor positions, keep the six-plane Geometry unchanged and create a
new receiver configuration with the explicit option:

```sh
python3 -B -m mosaixReplayer.five_layer_config \
  --input-config "$OLD_INPUT" --send-config "$OLD_SEND" \
  --swap-planes-0-1 --output-dir result/five-layer-swap01
```

For live MXCR input omit `--send-config`. Here `OLD_INPUT` and `OLD_SEND` are
original, unmapped configurations; generated output directories must be new.
The `input.json` identifies which original hardware `source_plane` belongs to
which logical `layer`. The mapping is Plane 00 -> Layer 1, Plane 01 -> Layer 0,
Plane 02/03/04 -> Layer 2/3/4; Plane 05 remains disabled. The input rows are
sorted by logical layer; all original hardware endpoints, GTA mappings and
readout options follow the hardware stream. The replay manifest still uses
original physical plane IDs, chip names and file paths. No raw bytes are edited.

Supply the generated `input.json` to the existing direct MXCR builder command
and use the unchanged logical alignment configuration (references 0 and 4).
Both synchronization modes consume the same logical assignments, and MXTF
still has active_layer_mask=31. The ordinary helper invocation without
`--swap-planes-0-1` retains the original identity mapping. Do not run the helper
again on an already remapped input. Start a new run without reusing alignment
corrections or monitoring snapshots from the previous mapping.

This option acts before MXTF serialization. If NestDAQ sends MXTF directly
without this builder, apply the same input mapping in NestDAQ instead; this
helper does not change MXTF already received by EICrecon. Do not also swap the
monitoring labels or the Geometry, since this would apply the correction twice.

## EICrecon and Alignment

Rebuild from the new checkout. All usual EICrecon parameters/plugins and PODIO
output remain unchanged. For the five-active-plane run, add:

```sh
-PMosaixTracking:MosaixAlignmentTrackSelection:requiredLayerMask=31
-PMosaixSplitting:alignmentConfig=/work/calibration/alignment/config/mosaix_five_yz.json
```

The first parameter requires one measurement from every active layer and no
outliers. The second config fixes layers 0 and 4, fits translations Y/Z for
layers 1–3, and gives Mille and Python Pede processing the same active layers.
The inactive layer has no alignment labels and is not moved. Use a fresh run,
Mille output directory and alignment mailbox; old six-layer results are not
valid for this configuration. The original six-layer default and rotation
models remain unchanged. Five-layer rotation convergence and independent
holdout tools are not validated by this change; start with `yz`.

## Validation before production

Use the pinned EIC Docker and existing dependencies setup. Example (build path
is an arbitrary new local path):

```sh
bash environment/run.sh cmake -S localDetEICrecon/experimental/telescope -B build/five \
  -DCMAKE_BUILD_TYPE=Release -DTELESCOPE_BUILD_MOSAIX_SPLITTING=ON \
  -DTELESCOPE_BUILD_MOSAIX_MONITORING=ON -DTELESCOPE_BUILD_STREAMING_SERIALIZATION=ON \
  -DTELESCOPE_BUILD_ZMQ_TRANSPORT=ON -DTELESCOPE_BUILD_ZMQ_EVENT_SOURCE=ON \
  -DTELESCOPE_BUILD_MILLE_PROBE=ON
bash environment/run.sh cmake --build build/five -j3
bash environment/run.sh python3 -B -m validation.check_hit_mxtf \
  --build build/five --output result/five-hit-smoke --seconds 2 --five
```

Check the five-plane case of `validation.check_mosaix_integration`, which exercises
MXTF → ACTS → Mille records and PODIO output, in addition to the existing six-
and four-plane cases. Confirm a full five-plane Track uses five measurements,
no inactive plane participates, the persistent active mask is 31, and the
Mille batch is sealed with the expected six Y/Z alignment labels. A successful
Mille record test is not evidence of numerical Pede convergence by itself;
perform an independent five-layer closure before automatic application.

## Local result size

`result/`, `build/`, `external/`, logs, ROOT and local captures are ignored by
Git. Do not commit generated results. Retain existing runs until they have
been archived and their integrity checked. A fresh clone does not copy ignored
results or local Docker/build data.

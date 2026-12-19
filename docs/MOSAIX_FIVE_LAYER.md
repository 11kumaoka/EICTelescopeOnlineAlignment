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
models remain unchanged.

## 新規 PC での再現手順

[統合手順の初回準備](MOSAIX_TESTBEAM.md#初回準備) に沿って
`feature/mosaix-beamtest` を clone し、固定 Docker、Mille/Pede、Web 依存、
Alignment provider、`build/digi`、`build/step1` を準備する。以下はホストの
リポジトリ直下で実行する。新規インストールは `external/install` を使う。
既存環境の `external/current` を使う場合は同じ prefix で一貫して実行する。

### シミュレーションと Online Alignment

入力と出力は新しいディレクトリに作る。最初の Geant4 と Digitization は
物質を含む全 6 層で実行する。5 層への射影は評価用の照合データと独立試料に限定する。
実際の再構成には 0〜4 の MXCR だけを使い、独立プロセスの Replayer →
ZeroMQ → TempTF Builder / MXTF Sender → ZeroMQ → EICrecon を起動する。
同じコンテナで Pede と独立品質評価も別プロセスとして起動し、最後は EOS で停止する。

~~~bash
unset TESTBENCH_CONTAINER TESTBENCH_IMAGE TESTBENCH_PLATFORM
export MILLEPEDE_PREFIX=/work/external/install
bash environment/run.sh bash -ec '
  export LD_LIBRARY_PATH="$MILLEPEDE_PREFIX/lib:${LD_LIBRARY_PATH:-}"
  r=result/five
  mkdir "$r"
  bash validation/run_mosaix_testbeam.sh simulate "$r/sim"
  python3 -B -m validation.export_hit_planes "$r/sim/full/response" "$r/hit-planes"
  python3 -B -m validation.mosaix_five_inputs "$r/sim" "$r/five-inputs"
  for mode in periodic hit; do
    extra=()
    if [[ $mode == hit ]]; then extra=(--hit-planes "$r/hit-planes"); fi
    for workers in 4 1; do
      python3 -B -m validation.check_mosaix_lifecycle --root "$r/sim" \
        --five-inputs "$r/five-inputs" --mode convergence --mxtf --monitor \
        --stream-podio --workers "$workers" --output "$r/$mode$workers" "${extra[@]}"
    done
  done
  for other in periodic1 hit1 hit4; do
    python3 -B -m validation.mosaix_stream "$r/periodic4" "$r/$other"
  done
  python3 -B -m validation.check_mosaix_statistics --truth "$r/sim/full" "$r"/{periodic,hit}{1,4}
'
~~~

最初の `periodic4/snapshots/latest.json` が生成されたら、別のホスト端末で次を実行する。
表示された URL を開き、L5 の非稼働と Statistics を確認する。Web の停止は Ctrl+C。

~~~bash
python3 -B visualization/mosaix/server.py --snapshots result/five/periodic4/snapshots --port 8080
~~~

各出力先の `planes.json` に L5 の接続先がないこと、`podio.json` に 5,494 events、
5,246 tracks、4,927 selected があることを確認する。これは上記固定サンプルの期待値。
`reconstructed.root` は全 Resolved Track、`monitoring.root` は監視用。
`proof.json` の収束と `mailbox/v1.json` の補正量を確認する。L0、L4、L5 は不変。
この試験はシミュレーション専用の Pede 警告許可条件を使用する。実機に転用しない。
6 層は [既定の手順](MOSAIX_TESTBEAM.md#シミュレーションと独立プロセス実行) を使う。

### 外部 MXTF と Run Control

[Run Control](MOSAIX_RUN_CONTROL.md) の例を新規ファイルにコピーし、Run 番号、受信先、
`active_layers` を設定する。L0〜4 なら `[0,1,2,3,4]` とする。GUI では L5 を外す。
Configure で選択条件 31 と `alignment.json` が固定される。Start と ready 確認後に
外部の Builder と Replayer を起動する。マスクは送信側でも設定する。停止は上流 EOS
または Operator Stop、続いて verify。Run Control 単体は Mille 出力までを担当し、
上記の自動更新試験とは別に運転する。他の層構成で直接 EICrecon を起動する場合は、
入力、選択マスク、固定層、補正対象、独立試料の有効層を合わせる。
5 層の回転補正は未検証。今回の 5 層プロファイルは Y/Z 並進のみ。

## Local result size

`result/`, `build/`, `external/`, logs, ROOT and local captures are ignored by
Git. Do not commit generated results. Retain existing runs until they have
been archived and their integrity checked. A fresh clone does not copy ignored
results or local Docker/build data.

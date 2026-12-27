# MOSAIX 共通 Geometry と Simulation

`geometry.mosaix` は、Beam Profile、RAW Replayer、JEvent Unfolder が共有する
6 層 MOSAIX の開発用配置と論理アドレスを提供する。公式 `DD4hep_SiTrackerBarrel`
で 1 層に 1 RSU、1 RSU に 12 Sensitive Tile を置き、156 × 444 Pixel/Tile は
`CartesianGridXY` Segmentation で表す。全 72 Tile、4,987,008 Pixel。
既定の寸法と `system=201` は検証用で、実機仕様の確定には測量と Decoder 照合が必要。

## Geometry を生成する

担当 Worktree ルートで実行する。XML の親ディレクトリは事前に作成する。
MOSAIX の Geant4 / Digitization 用 XML はローカル ACTS メタデータプラグインなしで読み込める。

```bash
mkdir -p result/mosaix
python3 -B -m geometry.mosaix result/mosaix/geometry.xml
```

`--config PATH` で [development.json](development.json) を置き換えられる。
設定値の長さは mm、回転ベクトルは rad。

| 設定 | 意味 |
| --- | --- |
| `layer_x_mm` | L0–L5 の Global X。既定は 250、300、350、400、450、500 mm |
| `flip_layers_x` | 反転する Geometry Layer 番号の配列（整数 0–5）。省略時と `[]` は反転なし |
| `flip_tile_row_layers` | 各 Tile 内の Row 方向を反転する Geometry Layer 番号の配列（整数 0–5）。省略時と `[]` は反転なし |
| `tile_row_orientation` | 旧 `tile_spacing_mm` 配置の互換用設定。`"uniform"` または `"alternating"`（省略時）。新しい標準配置には不要 |
| `tile_spacing_mm` | 旧規則配置の column/row 方向の Tile 中心間隔。新しい標準配置は `tile_poses` を使用 |
| `tile_poses` | 標準の 12 個の局所配置。論理 Tile 順に `center_mm` と `rotation_vector_rad` を指定し、各層で共有 |
| `pixel_pitch_mm` / `sensor_thickness_mm` | 既定は 0.0228 / 0.0208 mm と 0.05 mm |
| `module_size_mm` / `tube_radial_margins_mm` / `tube_length_mm` | Air module の 3 辺、Layer Tube の内外半径の余裕と長さ |
| `updates` | 順序付き Layer 補正。各バッチで Layer 番号をキーに Global `translation_mm` と `rotation_vector_rad` を指定 |

Run 93 の100,000 TFで試験した配置を標準 `development.json` の `tile_poses` に採用する。
Tile 中心間隔（4.5 / 11 mm）は維持し、全 Tile の Column 方向を Layer の Local +X に統一する。
T0–T5 は Local Column 軸周りに180°回転し、T6–T11 は無回転とする。
よって両バンクの Row 方向は逆向きで、Row ID 0 が中央の隙間に面する。
追加の向き選択オプションは不要であり、設置方向の例外は既存の
`flip_layers_x` および `flip_tile_row_layers` で指定する。

旧保存Runの再現性のため、`tile_spacing_mm` における `"uniform"`（奇数 Tile の
Local Y 軸周りの半回転）および `"alternating"`（奇数 Tile の Local Z 軸周りの半回転、
省略時）の意味は変更しない。明示した `tile_poses` にはこの旧規則を適用しない。
Simulation と再構成には同じ Geometry JSON を使う。

例えば `"daq_planes": [0, 1, 2, 6, 3, 4]` の配置で `"flip_layers_x": [3]` を指定すると、
L3（DAQ Plane 06）の全 Tile の位置と向きが Layer 中心を通る Global Z 軸の周りに 180° 回転する。
Monitoring X（Global Y）と面法線が反転し、Monitoring Y（Global Z）と Layer 中心は変わらない。
CellID、Pixel ID、GTA 番号、DAQ Plane 対応は維持される。

`python3 -B -m geometry.mosaix result/mosaix/flipped.xml --flip-layer-x 0 --flip-layer-x 5`
は L0 と L5 を反転する。CLI の指定は設定ファイルの指定に追加され、同じ Layer は一度だけ回転する。

`"flip_tile_row_layers": [1, 3]` は L1 と L3 の各 12 Tile を、それぞれの中心を通る
Local Column 軸の周りに 180° 回転する。各 Tile の中心と Column 方向を保ち、Row 方向と法線が反転する。
同じ Pixel ID の座標が反転前の `(column, 443 - row)` に対応する。規則配置と `tile_poses` の両方で
`flip_layers_x` と併用できる。`geometry.mosaix` と `geometry.mosaix.planes` のどちらでも
`--flip-tile-row-layer 1 --flip-tile-row-layer 3` で指定できる。

`--pose nominal` は設置方向を反映した補正前の配置。バッチの累積姿勢は `corrected`、`repeated`、以降
`update_3` のように指定する。Layer の更新時点の pivot を使い、子 Tile に同じ
剛体変換を適用する。XML 出力時に Tile 局所の保守的な境界箱による重なりと、
module・Tube・World の包含条件を検査する。
`--acts-metadata` で ACTS 変換向けのメタデータを付与できる。
その XML のロードには既存 `TestbenchBarrelMetadata` プラグインが必要。

## Python API と座標

```python
from geometry.mosaix import DESCRIPTOR, READOUT, Geometry, decode, encode, load_config, volume_id

geometry = Geometry(load_config(), pose="nominal")
cell = encode(0, 11, 155, 443)
layer, tile, column, row = decode(cell)
placement_id = volume_id(cell)
tile_local_mm = geometry.pixel_local(column, row)
pixel_global_mm = geometry.pixel_global(layer, tile, column, row)
layer_pose = geometry.layer_pose(layer)       # RigidTransform: layer → Global
tile_pose = geometry.tile_pose(layer, tile)   # RigidTransform: tile → Global
settings = geometry.config                   # 呼出側で変更可能なコピー
geometry.write_xml("result/mosaix/api_geometry.xml")
```

`geometry.tile_size_mm` は width、length、thickness、`geometry.compact()` は
XML の `ElementTree`。readout 定数 `READOUT` は `MosaixHits`。
`encode` / `decode` は整数の論理アドレス（Layer 0–5、Tile 0–11、Column 0–155、
Row 0–443）を検査する。`volume_id` は検証済み CellID から placement ID を得る。
薄い Silicon box の local X/Y は column/row、local +Z は法線。Pixel center の式は
`((column−77.5)×pitch_x, (row−221.5)×pitch_y, 0)`。Global は右手系で +X 下流。
Beam +Z 資料を取り込む右手系変換の候補は `(Xg,Yg,Zg)=(Zb,Xb,Yb)+origin`。
実験室原点や横方向の符号は測量待ち。

```text
system:8,barrel:3,layer:6,module:6,sensor:4,column:32:8,row:40:9
VolumeID = 201 | (layer << 11) | (1 << 17) | ((tile + 1) << 23)
CellID   = VolumeID | (column << 32) | (row << 40)
```

`barrel=0`、`module=1`、`sensor=tile+1`。未使用ビットは 0。
Layer の姿勢更新でも component 順序、VolumeID、CellID の論理的意味を保持する。
ACTS GeometryIdentifier はロード毎の参照 ID。 [暫定 Geometry Contract](../../validation/mosaix_geometry/GEOMETRY_CONTRACT.md)

## 公式 npsim と Digitization

担当 Worktree のルートから既定の固定イメージを使う。以下の結果ディレクトリは新規名で指定する。

```bash
env -u TESTBENCH_CONTAINER -u TESTBENCH_IMAGE -u TESTBENCH_PLATFORM \
  bash environment/run.sh python3 -B -m simulation.mosaix_geant4 \
  --output-dir result/mosaix_phase3_sim

env -u TESTBENCH_CONTAINER -u TESTBENCH_IMAGE -u TESTBENCH_PLATFORM \
  bash environment/run.sh bash -ec '
    cmake -S localDetEICrecon/experimental/mosaix_digitization -B build/mosaix_digitization
    cmake --build build/mosaix_digitization -j2
    for shot in tile0 tile11 tile_gap; do
      python3 -B -m simulation.mosaix_digitization \
        --geometry result/mosaix_phase3_sim/geometry.xml \
        --input "result/mosaix_phase3_sim/$shot/events.edm4hep.root" \
        --build build/mosaix_digitization \
        --output-dir "result/mosaix_phase3_digi_$shot"
    done
  '
```

Simulation は +X の 2 GeV 電子 pencil を 3 位置に入射し、`geometry.xml` と
`tile0/`、`tile11/`、`tile_gap/` に分けた `events.edm4hep.root` を生成する。
podio の `events` フレームに `EventHeader`、`MCParticles`、`MosaixHits`
（`edm4hep::SimTrackerHitCollection`）が入る。
各 shot の `simulation_qa.json` に全 Hit の CellID、Tile・Pixel、位置、時刻を記録する。

Digitization は固定版 EICrecon の公式 `SiliconTrackerDigi` を専用プラグインで登録する。
出力は `result/mosaix_phase3_digi_<shot>/digitized.edm4eic.root`。入力 collection を
保持し、`MosaixRawHits`（`edm4eic::RawTrackerHitCollection`）、
`MosaixRawHitLinks`、`MosaixRawHitAssociations` を追加する。
RAW Replayer の開発入力はこの ROOT の podio `events` フレーム内の
`EventHeader` と `MosaixRawHits`。RawHit は 64 bit `cellID`、signed int32
`charge`、signed int32 `timeStamp` を持つ。読み戻し監査の結果を
`digitization_qa.json` に保存する。

検証条件は threshold **0 keV**、time resolution **0 ns**。デポジットを比較しやすいよう
追加のエネルギーカットと時刻 smearing を無効にした。固定版で検証した規約では、
同一イベントの同一 CellID について、`charge` は各 `llround(EDep_GeV × 10^6)` の和、
`timeStamp` は最も早い時刻を ps に換算しゼロ方向に整数化した値。
別 CellID は同じ層でも保持する。この応答は実機の閾値、ADC 値、時刻基準、
タイムフレームや Hardware RAW の仕様を定めない。

固定版の標準 `algorithms_init` は ACTS サービスも初期化する。メタデータなしの
共通 XML では ACTS の「no tracking volume」が標準ログに記録されるが、
公式サービスは初期化の例外を保持し、今回の Digi は成功した。Digi の合否は
保存した PODIO 出力の検査で判定する。Navigation は別の監査で判定する。
[公式 EICrecon サービスの実装](https://eicrecon.epic-eic.org/doxygen/AlgorithmsInit__service_8h_source.html)

## 引き継ぎ

| 開発 | 共通 Geometry の利用方法 |
| --- | --- |
| Beam Profile | `Geometry.write_xml()` を npsim に渡し、`layer_pose()` / `tile_pose()` で照射位置を Global +X の共通座標へ変換する。 |
| RAW Replayer | `MosaixRawHits` の CellID を `decode()` で論理アドレスにする。Hardware mapping の番号変換は対象 Decoder と照合して定義する。 |
| JEvent Unfolder | frame 内の `MosaixRawHits` と `EventHeader` を入力にし、複数の Hit と 64 bit の CellID を保持する。時刻基準とイベント分割規則は DAQ 側で決める。 |

ACTS の既知の制限は Phase 2 の既定回転・再補正での行境界 Ray。L4/T2 は有効な
交差だが固定版の自動 SurfaceArray の候補から漏れ、監査は不合格となる。
Geometry の生成、Geant4、Digi はこの Navigation 監査と独立して実行する。
[Phase 2 の再現手順](../../validation/mosaix_geometry/PHASE2.md)

## Phase 3 の検証記録

固定環境は DD4hep 1.36、Geant4 11.3.2、EICrecon
`v1.37.0-14-g195966d4`、EDM4hep 1.0.0、EDM4eic 8.9.0、
ACTS 45.3.0、ROOT 6.38.00、podio 1.7.0。

| 射出・入力 | 結果 |
| --- | --- |
| Tile 0 `(249,11.25,5.5) mm` | Sim 6 → Raw 6。L0–L5 の Tile 0 |
| Tile 11 `(249,−11.25,−5.5) mm` | Sim 6 → Raw 6。L0–L5 の Tile 11 |
| 行内の Tile 間隙 `(249,0,5.5) mm` | Sim 0 → Raw 0。イベントと空 collection を保存 |
| 2 つの shot のデポジットを同じ検証イベントに配置し 1 CellID を重複 | Sim 13 → Raw 12。各層 2 RawHit、link と association は各 13 |

npsim 出力は `result/mosaix_phase3_sim`、再照合した Digi 出力は
`result/mosaix_phase3_checked_<shot>`（複数 Hit は `..._multi`）。
初回の Digi では時刻を四捨五入するとした監査の期待値が不一致だった。
固定版の整数変換に合わせて修正し、上の 4 ケースすべてで
CellID、電荷、時刻、EventHeader を読み戻して照合した。

複数 Hit の入力は同じ固定コンテナ内の `/work` で次のコマンドにより生成できる。
Digi に渡すときは `--input` をこの ROOT に、`--output-dir` を新規の結果先に変更する。

```bash
python3 -B -m validation.mosaix_geometry.multi_hit_fixture \
  result/mosaix_phase3_sim result/mosaix_phase3_multi.edm4hep.root
```

既存 7 層は Geometry 監査と npsim を再実行した。後者は SiMAPS 5、MPGD 3、
AC-LGAD 1 Hit で全 7 層をカバーした。共通化後の 1 層 Navigator 52/52、
6 層の微小回転 21/21、既定設定 19/21（既知の L4/T2 失敗）を再現した。
既存・新規の選択 Python テスト 69 件が合格した。
既存 7 層の Digitization 実行、CKF、Clustering、Millepede fit、実機 RAW は
この Phase の実行対象外。

# MOSAIX Geometry Phase 2A / 2B

方式 A の公式 `DD4hep_SiTrackerBarrel` で 6 層を作る検証。識別子と座標の
共有仕様は [Geometry Contract](GEOMETRY_CONTRACT.md) を参照。

## 再現

担当 Worktree のルートで実行する。固定イメージは Phase 1 と同じ
`eicweb/eic_xl@sha256:67c914295a92396040c3051360d70786df9c1ee8458264ad0b83cd1a8ccf3d05`
（linux/amd64）。DD4hep 1.36、ACTS 45.3.0、EICrecon
`v1.37.0-14-g195966d4` を使用する。イメージ内の Worktree は `/work`、
Git common directory のマウントは読み取り専用。

```bash
env -u TESTBENCH_CONTAINER -u TESTBENCH_IMAGE -u TESTBENCH_PLATFORM \
  bash environment/run.sh bash validation/mosaix_geometry/environment.sh

env -u TESTBENCH_CONTAINER -u TESTBENCH_IMAGE -u TESTBENCH_PLATFORM \
  bash environment/run.sh bash validation/mosaix_geometry/run_six.sh \
  build/mosaix_phase2 result/mosaix_phase2
```

実行ごとに新規の `result/` 下のディレクトリを使う。設定の変更は第 3 引数の
JSON で行う。既定値は [phase2_fixture.json](phase2_fixture.json)。生成 XML、
期待値、実測の JSON とログは result へ保存する。7 層 baseline と従来の
1 層 fixture は同じ実行内の `regression/` に保存する。

## 監査の境界

- Geometry conversion は一意な 72 VolumeID / DetElement / ACTS Surface を検査する。
  各 `tiles` 行に Layer / Tile、VolumeID、ACTS GeometryIdentifier、
  DD4hep パス、サンプル CellID、実測の中心と基底を記録する。
- 剛体比較は実測の Global 姿勢と層内相対姿勢を比較する。位置変更後の
  VolumeID と代表 CellID の一致を、別プロセスによる XML ロード間で確認する。
  論理 codec は別に全有効 Pixel を検査する。
- Navigator の期待値は監査した Tile 矩形との直線交差から求める。
  実測は公式 Navigator の sensitive surface 通知を使用する。各 ray は上流で
  一度だけ初期化し、下流終端まで同じ状態で追跡する。
- 実データの Hardware Address、CKF の Measurement 選択と Hole state、
  Geant4、Digitization、Clustering、Millepede fit、Online Alignment は今回の結果に含まれない。

## 配置と補正

| 項目 | 検証値 |
| --- | --- |
| Layer pivot の Global X | 250、300、350、400、450、500 mm |
| RSU 配置 | 1 Air module / Layer、module 軸は (−Y, −Z, +X) |
| Tile | 6 列 × 2 行、中心間隔 4.5 × 11 mm、奇数 Tile は Local Y 軸周りに 180° 回転し、全 Tile の Row 方向を統一 |
| Sensitive box | 3.5568 × 9.2352 × 0.05 mm、Silicon |
| Air module | 31 × 25 × 2 mm |
| Layer Tube | 内半径 X−5 mm、外半径 X+7 mm、長さ 32 mm |
| World | 各軸半長 1000 mm（既存テンプレート） |

`corrected` は L1/L4 に異なる Global 並進と回転ベクトルの指数写像を適用。
`repeated` は各層の更新後 pivot のまわりに 2 回目の補正を左から合成する。
`RigidTransform` と `rotation_exp` を使って層の Global 姿勢を更新し、
固定 module の局所座標に戻して component の XML 角を生成する。
XML 角は固定 DD4hep の Rx × Ry × Rz の順で直列化し、各 Tile の姿勢を
別プロセスで読み戻す。L0/L2/L3/L5 は両補正の対象外。

| 補正 | Layer | 並進 mm (X, Y, Z) | 回転ベクトル rad (X, Y, Z) |
| --- | --- | --- | --- |
| 1 回目 | L1 | (0.24, −0.54, 0.18) | (0.012, −0.010, 0.007) |
| 1 回目 | L4 | (−0.19, 0.58, −0.22) | (−0.010, 0.008, −0.009) |
| 2 回目 | L1 | (−0.17, 0.20, −0.16) | (−0.009, 0.006, 0.004) |
| 2 回目 | L4 | (0.13, −0.15, 0.15) | (0.007, −0.005, 0.007) |

上表は `phase2_fixture.json` の値。微小回転の対照設定
[`phase2_small_rotation.json`](phase2_small_rotation.json) は並進を維持し、
全回転ベクトルを 0.001 倍にする。どちらも仮配置の検証値。
Module と Tube は固定して Tile に共通変換を展開するため、許容範囲は
Air module の余裕に依存する。支持構造を追加する場合は、固定物と移動物の親子関係、
補正時の clearance と材料構成を再検証する。

## Seed の有効範囲

Phase 1 nominal の DD4hep Tube は半径 245–257 mm、半長 16 mm。
変換された ACTS `Vertex::Barrel` は半径 244–258 mm、半長 17 mm。
L0/T0 の 10 mm 上流 `(240,11.25,5.5)` mm は円筒半径 240.263527 mm で
この TrackingVolume の内半径より小さく、開始 Volume が未解決
（`No start volume could be resolved`）。1 mm 上流
`(249,11.25,5.5)` mm は円筒半径 249.254012 mm で初期化できた。

6 層の ACTS Volume は半径 244–508 mm、半長 17 mm。既存 `TelescopeSeed` と同じ
Global X=249 mm で開始する。生成器で L0 の X を変えた場合、監査は
L0 module pivot X−1 mm に置き、実際の最低階層の TrackingVolume が
解決されることを要求する。

| Ray | Seed Y, Z [mm]（概数） | 単位方向（概数） |
| --- | --- | --- |
| 全層・上側の Tile 列 | (2.25, 5.50) | (1, 0, 0) |
| 下側の Tile 列 | (2.25, −5.50) | (1, 0, 0) |
| 層ごとに異なる Tile | (11.34, 5.50) | (0.995974, −0.089638, 0) |
| 傾斜 | (2.247, 5.506) | (0.999978, 0.003, −0.006) |
| 列境界の内側 1 µm | (0.4726, 5.50) | (1, 0, 0) |
| 行境界の内側 1 µm | (2.25, 0.8834) | (1, 0, 0) |
| 一部の層のみ間隙 | (2.2725, 5.50) | (0.999747, −0.022494, 0) |

## 固定環境での結果

| 検証 | 結果 |
| --- | --- |
| 7 層 baseline / 1 層 fixture | 既存 7 面の監査と Navigator 3 ケースに合格。1 層は補正前後とも 26/26 |
| 6 層変換 | 各姿勢で Sensitive Volume、DetElement、一意な VolumeID、ACTS Surface / GeometryIdentifier が各 72。実 Geometry の 648 点で Pixel center と `CellID → Volume Context → SurfaceMap` を照合 |
| 全 Pixel の論理 ID | 各ロードで 4,987,008 点が固定 DD4hep の BitField coder と往復一致。範囲外の論理アドレス 8 件、無効 CellID 10 件を拒否 |
| 剛体補正 | 3 姿勢の Global 姿勢、層内相対姿勢、未補正層の姿勢が期待値と一致。全 72 VolumeID と代表 648 CellID が不変 |
| Envelope | 既定設定の全姿勢で TGeo overlap/extrusion 0。最小 Tile→Air module 余裕は nominal 0.975、corrected 0.542、repeated 0.722 mm。module→Tube は最小 3.5 mm、Tube→World は最小 493 mm。はみ出しを仕込んだ L1/T0 は Air module の包含検査で拒否 |
| 連続 Navigation・微小回転 | nominal / corrected / repeated が各 7/7、計 21/21 |
| 連続 Navigation・既定設定 | nominal 7/7、corrected / repeated 各 6/7。計 19/21 |

固定イメージ内の既存・新規 Python テスト 42 件も合格した。

微小回転設定での再現コマンドは次のとおり。

```bash
env -u TESTBENCH_CONTAINER -u TESTBENCH_IMAGE -u TESTBENCH_PLATFORM \
  bash environment/run.sh bash validation/mosaix_geometry/run_six.sh \
  build/mosaix_phase2 result/mosaix_phase2_small \
  validation/mosaix_geometry/phase2_small_rotation.json
```

既定設定の失敗は、行境界 Ray が補正後の L4/T2 を有効範囲内で交差するのに、
Navigator が通知しないケース。期待順は L0/T2 → L2/T2 → L3/T2 → L4/T2 → L5/T2、
実測順は L0/T2 → L2/T2 → L3/T2 → L5/T2 で、終了理由は `end_of_world`。
L4 の approach 面 (444.9943, 2.25, 0.8834) mm には到達する。
実測した自動 SurfaceArray では L4 の Z bin が nominal の 2 から補正後の 12 に増え、
その点での候補は L4/T11 と L4/T5 のみ。L4/T2 を対象にした公式 Surface の
有限範囲交差は 2 姿勢とも有効で、Navigator の候補漏れを確認した。既定設定の
監査はこの不一致を検出して終了コード 1 を返す。微小回転設定の終了コードは 0。
固定版に対応する公開ソースでは、中央 Cylinder Layer は自動ビニングを使い、
endcap 用の `surface_binning_n_*` 属性を参照しない。
[DD4hep Layer Builder](https://github.com/acts-project/acts/blob/v45.3.0/Plugins/DD4hep/src/DD4hepLayerBuilder.cpp#L220-L348) ·
[Layer の Surface 候補選択](https://github.com/acts-project/acts/blob/v45.3.0/Core/src/Geometry/Layer.cpp#L185-L198)

微小回転での合格は今回の形状・7 Ray の結果。実機の補正範囲や全入射角に対する
適用可否は、測量した Tile 配置の面境界・角度を走査して判定する。
同じ公式 Provider と Navigator で候補漏れを解消できる設定を評価し、CKF の独立 fixture
では可変 Hit 数の Seed と層別に測定・Hole を確認できる監査を用意する。

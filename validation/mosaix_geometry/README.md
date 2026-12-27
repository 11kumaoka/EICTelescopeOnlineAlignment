# MOSAIX Geometry Phase 1A / 1B

対象は **1 Plane / 1 RSU / 12 Tile の検証用 fixture**。実機の測量、DAQ mapping、
Digitization、CKF、Alignment fit は対象外。既存の nominal XML を材料・ワールドの
テンプレートとして読み込み、独立した XML を result 配下に生成する。

## 再現手順

担当 Worktree のルートで実行する。出力ディレクトリは実行ごとに新しい名前を指定する。

```bash
pwd -P
git rev-parse --show-toplevel HEAD --git-common-dir
git status --short --branch
docker info --format '{{.ServerVersion}}'
docker image inspect eicweb/eic_xl@sha256:67c914295a92396040c3051360d70786df9c1ee8458264ad0b83cd1a8ccf3d05
python3 -B -m unittest validation.test_environment_launcher validation.mosaix_geometry.test_fixture
env -u TESTBENCH_CONTAINER -u TESTBENCH_IMAGE bash environment/run.sh \
  bash validation/mosaix_geometry/environment.sh
env -u TESTBENCH_CONTAINER -u TESTBENCH_IMAGE bash environment/run.sh \
  bash validation/mosaix_geometry/run.sh build/mosaix_phase1 result/mosaix_phase1_docker
```

コンテナではランチャーが checkout を `/work` に、Git common directory を元の絶対パスへ
読み取り専用でマウントする。CMake cache とバイナリは `build/`、入力 XML・監査ログは
`result/` の担当 Worktree 配下。Geometry 実行に Mille/Pede は不要だが、環境監査では
実行時の prefix 解決を試す。

## Fixture の仮定

- +X 下流の barrel-compatible 表現。1 Tube 層と 1 Air module を用い、12 Tile は 6 × 2 の
  Silicon box。列・行方向の仮 pitch は 22.8 µm と 20.8 µm。箱の面内寸法は
  3.5568 × 9.2352 mm、厚さは仮の 0.05 mm。Tile 中心間隔は 4.5、11 mm。
- Module 中心は (250,0,0) mm、module 基底は (−Y,−Z,+X)。奇数 Tile を Local Y 軸周りに
  180°回転し、交互の Column 方向と共通の Row 方向を検査する。物理的な Tile 番号と GTA の
  対応を示す配置ではない。
- corrected は pivot (250,0,0) mm のまわりの Global 回転 Rx(+0.03) × Rz(−0.02) rad と
  Global 平行移動 (0.60, −0.35, −0.40) mm を適用する。1 回の共通変換を module 内の
  12 component 位置・姿勢に展開し、XML を別プロセスで再ロードする。比較器は
  Global 剛体写像と Tile 0 を基準にした相対姿勢の両方を検査する。
- 実験資料の +Z Beam 座標からの右手系変換例は
  `(Xg,Yg,Zg) = (Zb,Xb,Yb) + origin`。実験室の原点・横方向の符号は測量待ち。
  実機の面位置、間隔、支持構造、センサー厚、pitch 軸、ID、GTA/UTA と RRU 順序、
  Hardware Address の反転や Optical plate の測量基準も未確定。

## 方式と ID の判断基準

**方式 A** は既存 `DD4hep_SiTrackerBarrel` の 1 module に 12 sensitive component を
配置する。Barrel Constructor の XML には自由な Layer 親姿勢がないため、
fixture では `T_module_tile' = T_global_module⁻¹ × Δ_global × T_global_module × T_module_tile`
を使用する。位置と姿勢に同じ変換を適用し、配置の列挙順を保持する。
支持物の親子関係や一般の補正を含めた際は envelope 内の clearance を再検証する。

**方式 B** は既存の VolumeManager と ACTS Provider を使い、Layer の親変換と Tile ID を
直接記述する小規模な DD4hep Constructor を追加する。方式 A で必要な姿勢、安定した ID、
変換・navigation が成立する場合は A を優先する。明示的な親の更新や配置自由度が
必要になった場合に B を再評価する。Constructor を変える場合にも、Surface への変換と
同一 Plane の navigation はそれぞれ確認する。

方式 A の descriptor は
`system:8,barrel:3,layer:6,module:6,sensor:4,column:32:8,row:40:9`。
`sensor=tile+1`、`module=1` はこの fixture の Constructor 用の符号化。
fixture の `system=201` は仮の値。方式 B の候補は
`system:8,layer:8:3,tile:11:4,column:32:8,row:40:9`。
論理 Pixel Address はどちらも layer 0–5、tile 0–11、column 0–155、row 0–443。
実機用 system ID と descriptor を確定する際は Decoder と照合する。

## 合格条件

- **Baseline** は既存の `geometry.prepare` と `TelescopePhysicalGeometryAudit` を使用し、
  7 面の変換、従来の ID、包含・重なり、既存 Navigator ray を検査する。
- **MOSAIX conversion** は nominal と corrected の両方で 12 Sensitive Volume /
  DetElement / Surface、固有の VolumeID と ACTS ID、中心・法線・局所軸・bounds、
  1 Tile につき Pixel 9 点の CellID → Volume Context → SurfaceMap と位置往復、
  TGeo の overlap / extrusion 0 件を要求する。別プロセスの観測結果を比較し、
  剛体更新と VolumeID・サンプル CellID の不変性を確認する。
- **MOSAIX navigation** は各姿勢で 26 本。各 Tile の中心と境界の内側 1 µm、
  行・列の間隙を +X に横切る。交差対象だけが sensitive surface として通知され、
  間隙では sensitive surface の通知がなく、Navigator が終了することを要求する。
  これは面候補の検査であり、CKF が実際に生成する Hole state は後続 Phase で検査する。
  同じ層の複数 Hit を Geometry が統合・間引きする処理は置いていない。

## 実行記録（2026-12-12 JST）

開始時の `feature/mosaix-geometry` は
`a524bc56999fad339372aad1be991ca5740873eb`、作業ツリーは clean。
Docker の通常サンドボックスではソケットアクセスが拒否された。承認付き実行で daemon
27.3.1 と接続し、固定イメージを取得。イメージの digest は上記の値、architecture は
amd64。コンテナで `/work` と同じ HEAD、linked worktree の Git common directory の読み取りを確認した。

| 固定イメージ内 | 確認値 |
| --- | --- |
| DD4hep | 1.36 |
| ACTS | 45.3.0、CMake の commit 表記は `d1323a298-dirty` |
| EICrecon | `v1.37.0-14-g195966d4` |
| Geant4 | 11.3.2 |
| EDM4hep | 1.0.0 |
| EDM4eic | 8.9.0 |
| JANA | 2026.02.00 |
| ROOT / podio | 6.38.00 / 1.7.0 |
| CMake / Clang / Python | 3.31.11 / 20.1.8 / 3.13.12 |

Mille/Pede は既定 prefix の `/work/external/install/cmake/MilleConfig.cmake` が
存在せず、解決できなかった。Geometry のビルドと実行は既存の幾何依存だけで実行した。
ホスト Python 3.9.6 で既存 launcher 6 テストと fixture 2 テストが合格した。

初回のコンテナ実行 `result/mosaix_phase1_docker` は、既存 7 面の baseline と
MOSAIX の nominal / corrected の Geometry conversion が合格した。
剛体比較では XML 回転の合成順に不一致があり、Navigator は面から 10 mm
上流の開始位置で初期化に失敗した。固定版で観測した XML 角の適用順に合わせて
直列化を修正し、Navigator は交点の 1 mm 手前から再検証した。

再実行は同じ build directory と新規 `result/mosaix_phase1_checked` を使用し、
全体の終了コードは 0。

| 検証 | 実測結果 |
| --- | --- |
| 既存 7 層 baseline | 7 面、overlap 0、Navigator 3 ケース合格 |
| MOSAIX conversion | 各姿勢で Sensitive Volume 12、DetElement 12、一意な VolumeID 12、ACTS Surface 12 |
| 面と Pixel | 各姿勢の全 Tile で Tile local (x,y,z) と ACTS (loc0,loc1,normal) の基底、中心、bounds が一致。108 サンプル CellID が同じ Tile の Volume Context と対応 Surface へ到達し、位置往復に合格 |
| 剛体更新 | 12 中心・姿勢が共通の有限回転と移動に一致。Tile 0 基準の相対変換、12 VolumeID、108 サンプル CellID の不変性を確認 |
| TGeo overlap / containment | 2 姿勢とも overlap / extrusion 0 件（許容 1 µm の千分の一、すなわち 1e-6 mm） |
| 公式 Navigator | 各姿勢 26/26、合計 52/52。交差 Tile 以外の sensitive 通知なし。間隙 4 ケースは sensitive 通知 0 |

**判断。** 1 Plane の検証範囲では方式 A が成立した。次は方式 A で 6 Plane の
仮 Geometry を組み、層間 navigation、各層の複数候補、CKF の Hole state、
補正範囲での envelope clearance を検証する。出力する component の順序を
変更すると `sensor` が変わるため、論理 Tile 順を固定する。
実機向け Geometry と ID の固定には測量と Decoder 照合が必要。
Mille/Pede 依存解決、6 層 CKF、npsim/Digitization、実データの Hardware mapping、
Online Alignment は本実行の検証範囲外。

## Phase 2

6 層への拡張手順と固定環境での結果は [Phase 2 検証](PHASE2.md)、
他の開発で共有するアドレス定義は [Geometry Contract](GEOMETRY_CONTRACT.md) を参照。

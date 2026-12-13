# MOSAIX 暫定 Geometry Contract

この契約は 6 層の Geometry fixture を使うソフトウェア検証向け。実機の測量と
Decoder の照合後に、本番用の配置と Hardware Mapping を確定する。

6 層 compact の共通 API と `MosaixHits` / `MosaixRawHits` の利用手順は
[共通 Geometry と Simulation](../../geometry/mosaix/README.md) を参照。

## 論理アドレス

| 項目 | 有効範囲・個数 |
| --- | --- |
| Reference Layer | 0–5、上流から下流へ |
| RSU | 1 個 / Layer |
| Tile | 0–11 / RSU |
| Column | 0–155 / Tile |
| Row | 0–443 / Tile |

1 Tile は 69,264 Pixel、1 Layer は 831,168 Pixel、6 Layer は合計 4,987,008 Pixel。
Pixel は sensitive box の `CartesianGridXY` Segmentation で表す。
Tilt や配置補正によって sensitive volume や Pixel の論理アドレスは変化しない。
同じ Layer の複数 Hit はそれぞれのアドレスを保持する。

## 方式 A の検証用符号化

```text
system:8,barrel:3,layer:6,module:6,sensor:4,column:32:8,row:40:9
```

| フィールド | fixture での値 |
| --- | --- |
| system | 201（検証専用） |
| barrel | 0 |
| layer | 論理 Layer |
| module | 1 |
| sensor | 論理 Tile + 1 |
| column / row | 論理 Column / Row |
| 未割当 bit | 0 |

`VolumeID = 201 | (layer << 11) | (1 << 17) | ((tile + 1) << 23)`。
`CellID = VolumeID | (column << 32) | (row << 40)`。
論理範囲外、固定フィールド・未割当 bit の不一致は、fixture の論理 codec で拒否する。
Component は論理 Tile 順に生成する。Tile と Hardware GTA/UTA の対応は未確定。

DD4hep の `CellIDPositionConverter::findContext(cellID)->identifier` が
`ActsGeometryProvider::surfaceMap()` の検索に使う VolumeID。ACTS
`GeometryIdentifier` はロードされた TrackingGeometry 内の参照として扱う。
永続するアドレスを比較するときは VolumeID / CellID を使う。

## 座標と配置補正

Global は右手系でビーム方向を +X とする。外部の右手系 Beam +Z 座標からの
変換候補は `(Xg,Yg,Zg) = (Zb,Xb,Yb) + origin`。原点と横軸の符号は実験室測量待ち。
Fixture の Tile local XY を列と行に用い、各 pitch の検証値は 22.8、20.8 µm。
中央原点に対し Pixel center は `x=(column−77.5)×0.0228 mm`、
`y=(row−221.5)×0.0208 mm`、`z=0`。面法線は local +Z。
Tile の局所座標を配置で Global へ変換し、実際の ACTS Surface 基底と照合する。

Layer 補正は Global で定義した pivot・回転・並進を使い、同一 Layer の 12 Tile に
同じ剛体写像を適用する。各 Tile の中心を独立した pivot には使わない。
Component 順序、親子関係、寸法、Segmentation、VolumeID、CellID を維持する。
VolumeID と ACTS Surface の対応は各 Geometry ロードで監査する。

## 未確定事項と検証範囲

実機用 system ID、Plane 位置・姿勢、Tile 中心・間隔・姿勢、厚さ・支持構造、
GTA/UTA、Region と Hardware Pixel 順序・軸の反転は未確定。Fixture の値は
[`phase2_fixture.json`](phase2_fixture.json) と実行時の manifest に記録する。
今回の結果は DD4hep/ACTS 変換、構成した補正に対する ID・相対変換・包含の検証、
および公式 Navigator の直線 ray に適用する。CKF の Measurement/Hole state、
Geant4、実機 DAQ、Digitization、Clustering、Online Alignment は後続の検証対象。

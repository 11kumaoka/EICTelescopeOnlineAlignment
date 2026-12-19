# Step 2.3c　MXCR 時間同期と Offline Coarse Alignment

固定 EIC Docker での検証記録。2 GeV 電子のシミュレーションで両同期方式から
標準 Tracking まで復旧した。実測では補正を棄却した。Online 適用は行っていない。

## シミュレーションの経路と統計

保存済みの同一 Response（1 TF に電子1個、7,200 TF、4.32 s）から周期トリガー付き
全 DATA と、TRIGGER を使わない空 DATA 抑制済み Hit 相関用 MXCR を再生した。
6 plane の Replayer → direct_mxcr_zmq（TempTF Builder）→ MosaixMxtfSender →
ZeroMQ ACK → EICrecon で Unfolder 前の RecHit を取得した。両方式の MXTF の
SHA-256 は同一（先頭 f57183c5）。空 TF 1,380 件を含む全 TF と 33,117 Hit の
CellID、窓開始・長さを照合した。MC Primary の CellID は対応付け後の採点だけに使った。

先頭 4,800 TF で L0–5 の参照線 3,430 本（粒子あたり 71.46%）。
最初の 1,000 本だけで推定した。必要量は今回 1,383 粒子、ビーム時間 0.8298 s。
最後の 2,400 TF は推定から隔離し、TF 番号を 0 起点に戻して標準 Unfolder・CKF
（cut 15）で再生した。各プロセスは run 42、静的 v0 とし XML と入力のハッシュで分離した。
同一 XML・同一入力の再生結果は共有した。Mille の設定は Y/Z/Rx、1,000 accepted tracks。
Fine の採否・収束判定は今回実施していない。

|方式|最初の境界受信から必要 TF の enqueue まで|全親 TF 再生時間|4層の座標変換とフィット中央値|
|---|---:|---:|---:|
|Periodic Trigger|22.295 s|148.712 s|14.83 ms|
|Hit 相関|1.802 s|12.293 s|23.86 ms|

Hit 初期同期は 0.321 s。上記は異なる DATA 密度、並行実行を含む実時間。
enqueue は親再構成の終了時刻ではない。フィット時間は参照線作成や I/O を含まない。
実機での持続処理率は未評価。

## 変位と独立 Tracking

L1–4 の (Y,Z,Rx) は順に (d,d,−a)、(d,−d,a)、(−d,d,a)、(−d,−d,−a)。
d は軸ごとの変位。固定 L0・5 と各層中心を使い、Step 2.3a の検証用拡大 Air 領域で
各層12 Tileを剛体として扱った。走査では親座標を剛体変換した。
Hit 方式の d=10 mm、a=5 mrad では変位 XML からも親を再構成し、
参照線・窓・CellID の一致と座標成分差最大 1.41 nm を確認した。
Tracking の前後比較にはそれぞれ実際に XML を読み込んだ。

分母は全6層に各1 Hit の 1,707 TF。分子は外れ値なし6測定の Track がある TF。
両方式とも下表の通りで、異なる方式・条件を独立統計として加算できない。

|d|補正前 a=0|補正前 a=5 mrad|試験補正後（両方）|
|---|---:|---:|---:|
|0|1,469|2|1,469|
|3 µm|1,453|1|1,469|
|100 µm|0|0|1,469|
|1 mm|0|0|1,469|
|5 mm|0|0|1,469|
|10 mm|0|0|1,469|

補正後は 86.06%。無変位と同数で個々の Track の同一性は要求していない。
無変位→試験補正後で選択数 1,502→1,502、Residual RMS 6.560→6.573 µm、
層平均 RMS 0.190→0.344 µm、χ²/ndf 1.087→1.092。
3 µm 並進のみの改善は 0.94 ポイントで、既存の 1.5 ポイント超の採用条件に届かない。
全行が静的な試験適用で、採用を意味しない。

Coarse 候補は既存の出力精度（1 nm、0.1 µrad）で全条件が共通 XML になった。
最大変位での採用対応 3,984 件中、誤対応は観測 0 件。全条件で誤対応観測 0 件。
補正提案量と推定誤差は各 scan.json の proposal に mm、rad で保存した。

|層|補正後 Y (µm)|Z (µm)|Rx (mrad)|最大変位の正対応数|
|---|---:|---:|---:|---:|
|1|0.246|0.528|−0.0055|998|
|2|0.338|0.849|0.0227|996|
|3|0.016|0.621|0.0350|994|
|4|0.262|0.414|0.1243|996|

標準 PODIO ROOT は重複を除く13再生で計12,929イベント。監査数と照合し、
非空出力は先頭イベントで10コレクションを確認した。空出力はファイルの存在とサイズを確認した。

## 時間境界と異常注入

- 40 MHz、2,000 tick = 50 µs、12窓 = 600 µs。86,400 窓で window16 の周回を含む。
  周期は隣接 Trigger ID、Hit は local − offset と半開区間で照合した。
  L2 の MXCR に +1 窓を注入すると +1 と推定した。先頭に空の部分 TF が加わり
  末尾も部分 TF となった。7,201 TF の境界を補って比較すると全 Hit が一致した。
- 同期後の L2 のみ +1 窓ずらす割合を 0、1/10、1/2 とすると正対応 996、889、491。
  全 TF で +1 / −1 の場合は TF 境界を310 / 330 Hit が越え、最初の1,000参照線で
  候補が7 / 6件に減り棄却した。これは校正後の残留誤差を親データに与えた感度試験。
- 独立の100 TF 試験で直前の最終窓の600 Hitをトリガー後35 µsに送信し、
  遅着として集計され、正しい窓に届いた。遅着情報は Builder 側の記録に残る。
  sub_window_tick をゼロまたは最大に変更しても窓割当が不変であることを確認した。
- 既存 MXTF が渡すのは TF 相対窓。BoardTicks の絶対時刻やサブ窓位相の復元は保証できない。
  別途、既存の時刻情報付き ETFB v2 経路で合成1,000件と保存 fixture 3件を再生し、
  EventHeader の ns、窓の相対時刻、境界をまたぐ窓や欠落・timeout を検査した。

## 実測 MXCR（20261217_193254）

6ファイルから抽出。稼働 Tile 数は 12/11/12/12/11/10。
GTA と論理 Tile が同じと仮定した診断で、実機の設置向き・測量値・ビームエネルギーは未確認。

- 周期方式は Trigger ID 1–1001、ローカル時刻差 23,999–24,002 tick。
  1,000 TF、47,269 Hit を 33.86 s で再生。参照線候補 1,645 本の先頭1,000本で
  L1–4 全てがピーク不足または曖昧で棄却。L0 の最多画素が5,816/6,340、
  L2 が7,030/7,480。L5 は全 Hit 中29,270件を占める。原因特定には追加検査が必要。
- Hit 方式は先頭2 HEARTBEAT までの別時間帯を抽出し、空 DATA を除いた。
  100 / 700 ms でともに曖昧な相関のため MXTF 発行前に停止。
  校正・検証の計30ペア判定で失敗は21 / 10件。700 ms の失敗は全て L5 を含み、
  L0–5 の主・競合ピークはともに404。同期条件は緩和していない。
- 実測の粒子数、誤対応率、Tracking 復旧は未確定。次の切り分けには同一時間帯の
  両方式比較、画素占有率と L5 の時系列、実機の Tile 対応・向きの確認が必要。

## 微小回転

同じ Transform3D で TGeo AddNode と DD4hep Volume::placeVolume を比較した。
後者で 0.01、±0.2524、0.9 µrad の単位行列近傍の回転が消え、
1 µrad と π−0.2524 µrad は残った。交互に向きの異なる Tile で差が生じる。
該当時に Air module の座標系を中心回りに 100 µrad 傾け、各 sensitive component に
逆変換を合成した。包含・非重複を検査し、補正角自体は丸めない。
以前の20 GeV試験の丸め前提案と正負の微小回転を2 GeVの独立区間で再生した。
3条件それぞれ ACTS 72 Surface の理論値との差は最大で回転行列成分 2.76×10⁻¹⁶、
位置 5.69×10⁻¹⁴ mm 以下。20 GeV Fine の収束試験を再実行したものではない。

## 再実行

[周期再生手順](MOSAIX_PERIODIC_E2E.md) の full（7,200 TF、手順3まで）と
同じビルドを使う。以下は固定イメージ内で新しい出力先 r を使い順に実施する。
今回の保存先は result/sync。micro は以前の result/positive/strict/convergence.json を要する。

```bash
set -e
cmake --build build/step1 --target MosaixMxtfSender -j2
cp "$r/full/sim/events.edm4hep.root" "$r/full/sim/beam_profile.json" "$r/"
python3 -B -m validation.export_hit_planes "$r/full/response" "$r/hit-planes"
python3 -B -m validation.mosaix_primary_cells "$r/events.edm4hep.root" "$r/primary.json"
for m in periodic hit hit-displaced; do python3 -B -m validation.mosaix_sync "$r" "$m"; done
for m in hit periodic direct; do python3 -B -m validation.mosaix_sync_scan "$r" "$m"; done
for m in offset slips; do python3 -B -m validation.mosaix_sync_faults "$r" "$m"; done
python3 -B -m validation.check_mosaix_micro "$r"
python3 -B -m validation.check_mosaix_parent --build build/step1 --frames 1000
python3 -B -m validation.check_mosaix_parent --build build/step1 --saved-fixture
```

ホストで同じ相対パス r を指定し
`python3 -B -m validation.mosaix_capture ~/Downloads/MOSAIX_20261217_193254 "$r/real"`
を実行後、固定イメージで以下を実行する。stress は実測解析も行う。

```bash
for m in periodic hit hit-long; do python3 -B -m validation.mosaix_sync "$r/real" "$m"; done
python3 -B -m validation.mosaix_sync_faults "$r" stress
```

主な記録は各方式の manifest.json、scan.json、podio.json、hit-displaced/direct.json、
offset/hit/manifest.json、ticks.json、slips.json、micro/report.json、
real/capture.json、real/analysis.json と各 builder/audit.jsonl。

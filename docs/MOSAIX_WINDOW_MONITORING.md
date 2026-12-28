# MOSAIX Window Correlation Monitoring

## 操作と定義

[通常の起動手順](MOSAIX_HIT_MONITORING.md)で Snapshot を有効にする。
**Correlations** 内の Window で ±0（初期値）、±1、±2、Overlap を切り替える。
Pairs では Adjacent（隣接層、初期値）と Reference（基準層との比較）を選ぶ。
対応するヒストグラムがない旧 Snapshot では利用できない選択欄を隠す。
**Data quality** の **ΔWindow vs elapsed time** は基準層との符号付き差と経過秒の二次元分布だけを表示する。
Window と Pairs の設定はこの分布に影響しない。一次元分布は引き続き ROOT に保存する。
基準は起動時の `-PMosaixMonitoring:referenceLayer=0` で指定し、使用しない層は Inactive と表示する。

- JANA の処理順では Unfold と Fold の後、子がない場合も親 Timeslice で集計する。
  子への選別前の親 RecHit から RawHit の collection ID と index を確認して
  `MosaixTimeframeInfo::hits` を引く。同じ CellID の繰り返しも個別に数える。
- 従来の `corr_x_ref0_l1` 等は有効な半開時間区間に正の長さの共通部分があるペア。
  late、時間不明、未閉鎖の Board Window は除外する。
  BoardTicks の sequence は Window ID ではないため、この入力と旧 Snapshot は従来表示を使う。
- Direct MXCR は各層の Window16 を上流で 65,536 周期から展開した absoluteWindow と、
  各層の基準 Trigger からの relativeWindow を保持する。MXTF は TF 相対番号のみ。
  どちらも relativeWindow で比較し、層ごとの絶対原点の違いを持ち込まない。
  展開済み番号を再剰余せず、TF の両端や隣接 TF は接続しない。
- `corr_x_w2_ref0_l1` 等は番号を持つ全 Hit（late も含む）のうち同一 TF で
  |L1 − L0| ≤ 2 の全組合せ。X は global Y、Y は global Z。w0、w1 も同時に保存する。
- `delta_window_ref0_l1` と `delta_time_ref0_l1` は全ペアの L1 − L0。
  整数 −32〜+32 を表示し、外側は ROOT の underflow / overflow に残る。
  集計期間は処理開始から最新の完了済み親 TF までの累積（最終 ROOT は EOS まで）。
  Snapshot 間隔によるリセットも時間スライスによる切り出しもない。
  ペアは同一親 TF の基準層と対象層の直積で、空間距離、Track、子イベント、
  ±2 による選別はしない。使用可能な番号があれば partial TF、late も含む。
  各ペアの重みは 1。複数 Run が同一出力にある場合、各 Run の相対時間が重なる。
- 全ペアのため高占有時の処理量は基準層と対象層の Hit 数の積に比例する。
  偶然一致や頻出画素も含み、有限幅の TF では中央付近の組合せ自体が多い。

## 取得時刻と入力の指定

横軸は基準 Hit の Integration Window **開始時点**までの取得経過秒。
公称クロックで Window 番号を秒へ変換する。UTC、Trigger のサブ Window 位相、
転送・再生・処理時間は含めない。式は
`t = (offset + reference.relativeWindow) × durationSeconds`。
初期 12.8 ms を 256 分割し、長時間は ROOT が軸を倍に拡張する。

- Direct MXCR (ETFB) は追加設定不要。各層の最初の共通 Trigger が属する Window
  を原点に、展開済み絶対番号との差を relativeWindow として保持するので offset は 0。
  durationSeconds は当該層の MXCR ヘッダーの sync_interval_cycles / clock_hz。
- MXTF は TF 内番号のみを運び、幅は受信設定 telescope_zmq_source:integration_window_ps
  を秒換算する。direct_mxcr_zmq は送信前に出力先の acquisition.jsonl に TF ごとの
  offset を書く。受信側の起動時に同じファイルを
  `-PMosaixMonitoring:acquisitionLog=/path/to/builder/acquisition.jsonl` で指定する。
  同一ファイルを読み書きできる新規 Run ディレクトリを使う。
  Periodic Trigger では全使用層の min(window_begin − first_trigger_window) が
  MXTF 投影で引いた原点。Hit-based では同期済み frame.begin と最初の frame.begin
  の差を使う。先頭の partial TF も固定枠の開始を 0 とする。
  Sub-Timeframe 用の subtf-windows.jsonl は従来どおり送信後に記録する。
- 既存 MXTF の再生で TF ID が 0 起点かつ取得間隔が一定と確認できる場合だけ、
  ログの代わりに `-PMosaixMonitoring:windowsPerTF=12` のように指定できる。
  offset は timeframe_id × 設定値。今回の[実測記録](../mosaixReplayer/docs/mxcr-193254.md)
  は 40 MHz、2,000 cycles、12 Window/TF なので 50 µs/Window、600 µs/TF。
  1,000 TF の取得範囲は [0, 0.600) 秒。周期の異なるデータへの流用は不可。
- MXTF の設定なし、ログの欠損や Run ID・番号・TF 順序の不一致などでは該当する
  時間分布への記入を省略し、画面で時刻のないペア数を表示する。
  ΔWindow 一次元分布と空間相関は継続する。誤った幅や同じ識別子のログ再利用は検出できない。

## 親 TF 境界の検証

±2 でも隣接 TF は探索しない。12 Window の TF で末尾 10, 11 と次の先頭 0, 1 に
各層 1 Hit ずつ置いた試験では、同一 TF 内の 8 ペアを記録し、境界をまたぐ
Δ = −2, −1, +1, +2 の各 2, 1, 1, 2 ペアは除外した。
実測で隣接 TF を独立に照合した結果は以下の通り（各軸共通）。
除外数は時間条件に合う候補で、物理的な対応や効率の低下を直接示さない。

|対象|同一 TF ±2|境界 ±1 の除外数|境界 ±2 の除外数（±1 込み）|隣接 TF 込み ±2|
|---|---:|---:|---:|---:|
|L1|2,041|69|199|2,240|
|L2|18,061|624|1,950|20,011|
|L4|5,181|172|536|5,717|

## 2026-12-20 の比較

固定 EIC 環境で MXTF を EICrecon に送信し、ROOT の X–X、Y–Y 件数と
ΔWindow の各ビン、時間分布の射影を入力データから計算した期待値と照合した。
模擬入力は各層 1 Hit/TF、座標を TF ごとに動かした。表は対象層ごと、各軸のペア数。

|入力|基準|±0|±1|±2|ΔWindow|
|---|---|---:|---:|---:|---|
|6 層、ずれなし|L0|12|12|12|0 に 12|
|5 層、固定 −2|L2|0|0|12|−2 に 12|
|6 層、4 TF ごとに +1|L0|4|8|12|0, +1, +2, +3 に各 4|
|実測 L1|L0|665|1,406|2,041|最頻値 0|
|実測 L2|L0|4,164|11,502|18,061|最頻値 0|
|実測 L4|L0|1,352|3,311|5,181|最頻値 0|

増加試験では基準 Hit は各 TF の Window 5。Δ ごとの平均取得時刻は 1.15、3.55、5.95、8.35 ms。
50 µs ビンの中心で求めた平均はそれぞれ 25 µs 後になる。
+3 は相関から外れても時間分布に残った。別途、層ごとに異なる絶対原点で
Window16 境界をまたぐ Direct MXCR の入力を使い、偶数層 0、奇数層 +1 を確認した。

実測は既存の 4 層 MXTF、1,000 TF、16,630 Hits、100 TF/s 設定。
入力 SHA-256 は `b8833c7e9ea847051cca1283f7d76e36b4e92657e6d6e9c5d62bfe19b2fcde6b`。
連続 250 TF ごとに集計してもすべての層で最頻値は 0。
ROOT GetCorrelationFactor で得た X / Y の相関係数は次の通り。

|対象|±0|±1|±2|
|---|---|---|---|
|L1|0.687 / 0.375|0.478 / 0.254|0.381 / 0.191|
|L2|0.081 / 0.046|0.046 / 0.025|0.016 / 0.011|
|L4|0.000 / −0.068|−0.002 / −0.039|−0.013 / −0.041|

この範囲では、時間とともに進む整数 Window のずれや、幅拡大による明瞭な相関回復は確認できない。
4 層の短い再生結果から他の Run や長時間の同期を判断することはできない。

## 再現

更新後のビルドと実測再生（monitor_measured_mxtf が windowsPerTF=12 を指定）を終え、同じ作業ディレクトリ変数 r を使用する。

```sh
bash environment/run.sh python3 -Bu -m validation.check_mosaix_windows \
  --build "$r/build" --output "$r/windows" --measured "$r/measured"
bash environment/run.sh python3 -Bu -m validation.check_mosaix_monitoring \
  --build "$r/build" --output "$r/wrap"
```

## 回帰試験

- CTest 14/14 合格。BoardTicks の時間境界、重複 CellID、子 0 件の親も確認した。
- MXTF と ETFB で Monitoring ON/OFF と 1/4 worker の再構成結果が一致した。
  6 層の 96 TF で 192 イベント、168 resolved tracks。実測では 13 イベント、0 resolved tracks。
- Track 有効時の最終 ROOT と最終 Snapshot は全 75 Histogram が一致した。
  取得時刻軸のビンも worker 間で比較する。
- Chrome と JSROOT で実測の各幅、ΔWindow、非稼働層、拡大表示を確認した。

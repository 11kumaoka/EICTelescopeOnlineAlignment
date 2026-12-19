# MOSAIX Window Correlation Monitoring

## 操作と定義

[通常の起動手順](MOSAIX_HIT_MONITORING.md)で Snapshot を有効にする。
**Correlations** の Window 選択で ±2（初期値）、±1、±0、従来の Overlap を切り替える。
**ΔWindow** の上段は符号付き差、下段は経過秒との二次元分布。選択幅はこのタブに影響しない。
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
  時刻は最初の親の集計からの単調時計で、初期 60 秒を 120 分割し、長時間は軸を倍に拡張する。
  再生時は再生速度や処理待ちの影響を受け、実験の取得時刻は復元できない。
- 全ペアのため高占有時の処理量は基準層と対象層の Hit 数の積に比例する。
  偶然一致や頻出画素も含み、有限幅の TF では中央付近の組合せ自体が多い。

## 2026-12-19 の比較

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

増加試験では Δ ごとの平均経過秒が 0.375、1.25、2.375、3.25 と推移した。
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

通常のビルドと実測再生を終え、同じ作業ディレクトリ変数 r を使用する。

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
  別実行間では処理時刻が異なるため、時間軸のビン一致は要求しない。
- Chrome と JSROOT で実測の各幅、ΔWindow、非稼働層、拡大表示を確認した。
  再試行では増加試験の各段階が 0.5、1.5、2.5、3.5 秒となり、順序は同じだった。

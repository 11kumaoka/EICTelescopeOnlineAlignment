# Step 2　Hit相関による層間の整数Window校正

[Step 1](mxcr-local-time.md) の LocalClock で復元した DATA を
[hit_time.py](../hit_time.py) に渡す。Trigger を使う既存TF Builderからは独立したモジュール。
各層で同じWindow幅、同じ期間を含む収録、期間中は一定の整数ずれを仮定する。
層間の周波数差、ドリフト、サブWindow位相は推定しない。
各層のヘッダから得たWindow幅が設定値に一致することを呼び出し元で確認する。

## 使用例

```python
from mosaixReplayer.hit_time import Calibration, CalibrationConfig
from mosaixReplayer.mxcr_local_time import LocalClock

cfg = CalibrationConfig(layers=(0, 1, 2, 4), reference=2, radius=512,
                        window_ps=50_000_000, calibration_ms=100, timeout_s=5.)
clocks = {i: LocalClock(i, audit=print) for i in cfg.layers}
job = Calibration(cfg, start=0)
# receive() returns (layer, decoded_record) or None on an idle poll.
while job.poll() is None:
    item = receive(timeout_ms=10)
    if item is not None:
        layer, record = item
        job.feed(clocks[layer], record)
if job.result["status"] == "synchronized":
    print(job.result["offsets"])
```

既にLocalClockを呼んでいる場合は、各出力に `job.observe(obs)`、
Heartbeatの全出力を処理後に `job.advance(clock, heartbeat_at=received_at)` を使う。
同じ入力を両経路で二度処理しない。時刻には同じ単調時計を使う。
`start` は校正用に全層を取得し始めるローカルWindow番号。
途中参加時は各層で取得済みの範囲を考慮して共通の開始番号を選ぶ。
校正を終えた後はLocalClockの消費を呼び出し元で続ける。
`job.corrected_window(obs)` は元のレコードを変更せず、
`local_window - offset[layer]` を返す。例えば L5 が基準層より263大きい場合は263を引く。
層のリセットを検出したら全層の校正を破棄し、新たな共通区間で再校正する。
同期中の入力を後で使う場合は別途保持する。

## 移植用の計算仕様

1. 各層の Local Absolute Window ごとに (GTA, column, row) の集合を作る。
   STATUS、Trigger、Empty DATA は票を持たない。同一層内で同じWindowの重複は1票。
   区間ごとにガードを含むWindow数の25%超に現れるPixelを校正から除外する。
   除去後のHit有無をビット列にする。元のDATAは変更しない。
2. 区間 [a,b) について `Cij(d) = Σ H_i(w) H_j(w+d)` を計算する。
   全候補で同じ b−a 個のWindowを調べる。実装はシフト、AND、popcount。
   基準層から他層へは ±R、他層同士は ±2R を探索する。
   d は後者のローカル番号から前者の番号を引いた値。
3. 最大Binを除く中央値 B、中央値からのRMSと √B と1の最大値 S を計算。
   最大値 P が20以上、(P−B)/S が6以上、2番目のBinとの差が10以上を要求する。
   同率首位にはlagを付けない。強度は選別用指標で、統計的な有意確率ではない。
   しきい値はシミュレーション用の初期値。設定は CalibrationConfig を参照。
4. 最初の区間の基準層ペアから候補を得る。全ペアのピークが候補差と一致し、
   かつ独立した後続区間でも全ペアが同じ条件を満たす場合だけ確定する。
   検証区間での再推定による候補の差し替えはしない。
   不確定、時計異常、期限切れは offsets=null。層ごとの部分確定はしない。
   同時性を持つ外来ノイズは粒子と識別できないため、実測での別評価が必要。

## 時間と範囲

物理区間は N = ceil(calibration_ms × 10⁹ / window_ps)。
各区間の前後に2Rずつ確保し、両区間のガードの間にも2R空ける。
全長は2N+10R。既定値では次のようになる。

| 種類 | ローカルWindowの半開区間 | 時間幅 |
|---|---|---:|
| 校正 | [1024,3024) | 100 ms |
| 検証 | [6096,8096) | 100 ms |
| 全入力範囲 | [0,9120) | 456 ms |

- first_heartbeat_s は最初のHeartbeat到着まで。ready_s は層別に必要範囲が揃ったHeartbeatまで。
  全層で anchor−lag が入力範囲の終端以上になった時点の最大到着時間が anchor_wait_s。
- physical_ms は校正一区間の幅。support_ms は検証とガードを含む物理時間幅。
- compute_s はHot Pixel抽出から全ペアの判定までの実行時間。
- elapsed_s は開始から判定までの実経過時間。LocalClock復元・入力処理を含む。
  timeout_s は別設定で既定5秒。入力待ち中も poll() を呼ぶ。
  期限は協調的に検査し、超過後に確定値を返さない。ブロッキングI/Oの中断は呼び出し側で行う。

## 再現

```sh
bash environment/run.sh python3 -B -m unittest discover -s mosaixReplayer/tests -v
r=$(mktemp -d result/hit-time.XXXXXX)
bash environment/run.sh python3 -Bu -m validation.check_hit_time --output "$r/sim"
```

固定乱数seed 1729。1秒分のPoisson入射を生成し、1層1 GTA、粒子あたり隣接2 Pixelの
MXCR DATAを符号化してDecoderとLocalClockを通す。周期Triggerは生成しない。
理想条件のみHeartbeatを開始約1秒後に投入し、他条件は待ちを省いて再生する。
シミュレーション入力の生成と作図は実経過時間に含まない。実機性能の測定ではない。
ノイズは各層独立、Hot Pixelは各Windowで40%の確率で発火。
Zero Suppressionの比較には同じPixel列を使用する。
真値を知るのは入力生成と出力検証だけ。
各JSONの phases 内の first_lag と counts が全Bin、隣接Bin間隔は1 Window。
各PNGは推定区間と検証区間を重ねて表示する。summary.json は結果と時間を集約する。

## 今後の課題

- 通常運転でのREADOUT_STATUSを使った時刻復元の低遅延化
- Heartbeat欠損時のバッファ上限、破棄・再開手順の検討
- 許容遅延の実測評価
- 未解決レコードの原データを実運用でも保存する仕組み

## 固定EIC Dockerでの再検証（Step 2）

`environment/run.sh` の固定イメージ（linux/amd64、digest先頭 67c914295a92）を使用。
seed 1729、50 µs、基準層0、探索半幅512 Window。標準試験は各条件1回。
1秒分の入力には周期Triggerがなく、真値は入力作成と判定後の採点にだけ使用した。
層ごとのオフセットは符号付き整数で、正の値はローカル時刻から引く。

| 条件 | 判定 | 最大絶対誤差（Window） |
|---|---|---:|
| 6層、2.5 kHz、効率100%、ノイズなし | 確定 | 0 |
| 独立ノイズ各層500 Hzを追加 | 確定 | 0 |
| さらに効率を80%に低下 | 確定 | 0 |
| さらに各層1画素を40%のWindowで発火 | 確定 | 0 |
| さらにEmpty DATAを抑制 | 確定 | 0 |
| 同条件で4層（0,1,2,4）、基準2 | 確定 | 0 |
| ビームなし、ノイズなし | 未確定 | — |
| ビームなし、各層独立ノイズ2.5 kHz | 未確定 | — |

6層の推定値は層番号順に [0, 3, −2, 5, −7, 263] Window、
時間では [0, 150, −100, 250, −350, 13150] µs。
4層の推定値は [2, 5, 0, −5] Window。Empty抑制前後で両区間の全ペアの全Binと品質指標が一致した。
4層の独立ノイズを50 seedで調べる単体試験でも誤確定0件。
同期ノイズ、実機の検出効率やビーム分布に対する誤確定率は未評価。

### Plane 0 → 5 の相関

| 条件・区間 | 最大Binの位置 | 最大票数 | 背景中央値 | 次点票数 | 強度 |
|---|---:|---:|---:|---:|---:|
| 理想・校正 | 263 | 215 | 22 | 37 | 41.15 |
| 理想・後続 | 263 | 232 | 27 | 42 | 39.45 |
| 抑制あり・校正 | 263 | 146 | 26 | 41 | 23.53 |
| 抑制あり・後続 | 263 | 149 | 25 | 42 | 24.80 |
| ノイズのみ・校正 | 151 | 45 | 30 | 44 | 2.74 |
| ノイズのみ・後続 | 243 | 48 | 32 | 47 | 2.83 |

ノイズのみの最大Binは両区間で位置が異なり、強度と次点との差も基準未満。
6層では校正と検証で各15ペア、4層では各6ペアが一致した場合だけ採用する。
[理想条件の全15ペア](figures/hit-time-ideal.png) と
[ノイズのみの全15ペア](figures/hit-time-noise.png) で両区間を重ねて比較できる。

### 時間管理と異常時の挙動

理想条件の1回の測定で、Heartbeat到着まで1.004秒、相関計算41.3 ms、
LocalClockと入力処理を含む全経過2.050秒、期限5秒。校正と後続検証は各100 ms、
ガードを含む物理区間は456 msであり、実経過時間には加算しない。
全体期限を10 msに短縮した試験では10.08 msで timeout、offsets と offsets_us は null。
LocalClock の上限超過も invalid_clock とし、部分データで同期しない。
Replayerの回帰試験128件成功（Hit校正16件を含む）。

追加試験では基準層5、半幅270で [−263, −260, −265, −258, −270, 0] を復元した。
基準層0、半幅256では +263 が範囲外となり、全層を未確定とした。

```sh
r=$(mktemp -d result/hit-time-extra.XXXXXX)
bash environment/run.sh python3 -B -m validation.check_hit_time \
  --case ideal --reference-layer 5 --radius 270 --calibration-ms 100 \
  --min-pairs 20 --timeout 5 --output "$r/ref5"
bash environment/run.sh python3 -B -m validation.check_hit_time \
  --case ideal --radius 256 --output "$r/limited"
# 意図的な期限超過。結果を保存して非ゼロで終了する。
bash environment/run.sh python3 -B -m validation.check_hit_time \
  --case ideal --timeout 0.01 --output "$r/timeout"
```

`--case` は繰り返し指定できる。省略時は標準8条件を検査する。
全体期限切れの場合も設定、予定区間、時刻と失敗判定を JSON に残す。
相関を計算できなかった場合はヒストグラムを生成しない。

## Step 2.5　Integration Window の位相差

`CalibrationConfig(phase_tolerance=.25)` で隣接2 Bin の評価を有効化する。
既定の None は従来の単一 Bin 判定を維持する。Periodic Trigger 経路は使用しない。

1. 最大 Bin と隣接する強い方の Bin を除いて背景中央値と散らばりを測定する。
   隣接 Bin が背景を散らばりの3倍以上超えれば一組とし、背景差引後の票数で
   重み付けした重心を `phase` とする。入射位相がほぼ一様で占有率が低い場合の近似。
2. 離れた候補についても隣接 Bin の超過票を合算し、最大単独票と合算超過票の
   両方で競合との差を要求する。強度は超過票を散らばりと採用 Bin 数の平方根で割る。
3. 校正時の基準層ペアから得た小数値の差を全ペアの実測重心と照合し、独立した後続区間でも
   同じ差からの残差が許容値以下の場合だけ確定する。検証側での再調整は行わない。
4. 推定位相 `phase_offsets` は診断用。補正には各層で一度だけ floor(推定値+0.5) した
   `offsets` を使う。ちょうど半周期なら同距離の2整数があり、有限統計で選択が変わり得る。
   粒子ごとのサブWindow時刻は復元できず、補正後も隣接 Window に分離し得る。

固定 EIC Docker、seed 1729、2.5 kHz、50 µs。連続到着時刻 t に層別のずれを加えてから
floor(t+offset) を MXCR に符号化した。100 ms ずつの校正・検証を使用。
理想条件の L0–L3 は +5/+6 に113/117票、後続では118/139票を観測した。

| Plane | 真値 | 理想での推定 | 効率80%、500 Hzノイズ、Hot Pixel、抑制あり | 整数補正用 |
|---|---:|---:|---:|---:|
|0|0|0|0|0|
|1|3.25|3.296|3.273|3|
|2|−2.4|−2.376|−2.363|−2|
|3|5.5|5.511|5.513|6|
|4|−7.7|−7.636|−7.653|−8|
|5|263.6|263.624|263.619|264|

![基準層との相関](figures/hit-phase.png)

4層（0,1,2,4）も確定。無ビームと独立ノイズのみはともに未確定。
離れた同強度のピーク、別の2 Bin 候補、後続区間での位相変動も単体試験で棄却した。
これは特定条件の試験であり実機の推定精度保証ではない。

```bash
r=$(mktemp -d result/phase.XXXXXX)
bash environment/run.sh python3 -B -m validation.check_hit_phase "$r/phase"
bash environment/run.sh python3 -B -m validation.check_hit_time --output "$r/integer" --no-plots
```

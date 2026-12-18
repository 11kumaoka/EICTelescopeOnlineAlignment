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

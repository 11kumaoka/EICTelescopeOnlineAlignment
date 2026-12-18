# Step 4　Hit同期による固定幅TF

[HitSynchronizer](hit-buffer.md) の Batch を [FixedTFBuilder](../hit_tf.py)
へ順番に渡す。Periodic Trigger、Truth、MXTF、通信処理に依存しない。

```python
from mosaixReplayer.hit_buffer import HitSynchronizer
from mosaixReplayer.hit_time import CalibrationConfig
from mosaixReplayer.hit_tf import FixedTFBuilder

cfg = CalibrationConfig(phase_tolerance=.25, timeout_s=10.)
sync = HitSynchronizer(cfg, audit=print)
builder = FixedTFBuilder(cfg, {i: (0,) for i in cfg.layers},
                         suppressed=True, tf_width_us=600)

for layer, record in decoded_streams:
    batch = sync.feed(layer, record)
    if not batch.accepted or sync.state in ('FAILED', 'RESYNCHRONIZING'):
        raise RuntimeError(sync.reason)
    for frame in builder.consume(batch):
        inspect_frame(frame)
for frame in builder.consume(sync.finish()):
    inspect_frame(frame)
```

上記は各層GTA 0のみのシミュレーション例。実際の有効GTAと抑制設定を指定する。
4層では cfg の layers を (0, 1, 2, 4) にする。無入力中も sync.poll() を呼ぶ。
同期失敗時は未受理入力、sync.retained()、builder.abort() が返す未公開の
観測を退避する。新しい同期試行には sync.restart() と同じ builder を使用する。
新たな収録開始位置が既知の場合は local_starts を再指定する。
解放番号の飛び・再送、古い Calibration ID、Watermark 後退はエラーとなる。
進行量が一度に max_advance_windows（既定100,000）を超える場合も大量の空TF生成を防ぐため停止する。
consume が拒否した Batch は呼び出し側で保持する。

## 時間と観測範囲

- 50 µs × 12 = 600 µs。幅は整数µsで指定し、積分Windowの整数倍に限る。
  位相推定を有効にして校正し、割当は整数補正値を使う。
  各観測の observation.window がローカル時刻、window が補正時刻で、
  calibration_id と元の MXCR レコードも保存する。
- 補正時刻 w に対し先頭は (w // 幅) × 幅。区間は [begin, end)。
  例として −1 は [−12, 0)、0 は [0, 12) に入る。
  tf_id は最初の公開から0始まりで同一 builder 内の再同期を通じて単調増加する。
- Batch.progress は全有効層の補正済み境界を持つ。運転中は
  min(anchor − lag − offset) が end 以上になってから確定する。
  lag は既定4 Windowの許容遅延という仮定。無通信層の時刻を外挿しない。
  層別の開始は宣言した local_starts（既定は各層0）から offset を引く。
  最初のHitを開始時刻にすると抑制区間を失うため、収録途中からは明示指定する。
- 全層の正常終了時だけ、層ごとに最終anchorと最終観測Windowの次の大きい方を
  ローカル終端として残りを解放する。未解決の末尾は Step 3 で停止する。
  各層とTFの交差区間を coverage に保存し、一層でも全幅を覆わなければ partial。
  層の観測範囲外を欠損や空DATAに数えない。
- coverage 内の各 (Window, GTA) について、Empty DATA も受信済みと数える。
  非抑制でDATAがなければ missing。抑制時は suppressed_or_unknown とし、
  別途欠損が判明した場合は該当解放時に known_losses として
  (層, 補正Window, GTA) を渡すと missing になる。
  STATUS や Heartbeat だけでは抑制と紛失を識別できない。
  この検査はスロットの有無を調べるため、同一スロットの複数パケットの一部欠落までは保証しない。
  partial と DATA 欠損は独立で、公開済みTFは遡及変更しない。

## 固定EIC Dockerでの検証

```sh
bash environment/run.sh python3 -B -m unittest discover -s mosaixReplayer/tests
bash environment/run.sh python3 -B -m unittest discover -s validation -p 'test_timeframe*.py'
bash environment/run.sh python3 -B -m validation.check_hit_tf
```

単体・回帰試験は144件と27件が全件成功。シミュレーションは seed 1729、2.5 kHz、初期1秒、後続800 Window。後続に層ごとに3件のDATAを追加し、
うち1件は逆順で入力。後続のDATAがない時間は非抑制条件では意図的な欠損となる。
初期分を含む全DATAについて層・ローカル時刻・原バイト列を順に照合し、
補正値、TF所属、時刻順、TFID連続性、部分TF判定も検査した。

|条件|初期DATA|全DATA|Pixel Hit|TF|部分TF|運転中の全層DATAなし・全幅TF|
|---|---:|---:|---:|---:|---:|---:|
|6層 整数|120000|120018|29598|1756|46|42|
|6層 非整数|120000|120018|29598|1756|46|42|
|6層 非整数・抑制|56007|56025|74241|1756|46|42|
|4層 非整数・抑制|37502|37514|49614|1735|3|63|

抑制条件には効率80%、500 Hzノイズ、Hot Pixelを含む。DATA欠損・重複・誤割当は
入力との照合で全条件0件。整数条件の推定値は [0, 3, −2, 5, −7, 263]。
非整数 [0, 3.25, −2.4, 5.5, −7.7, 263.6] には [0, 3, −2, 6, −8, 264] を適用した。
時刻20016.1の共通粒子は整数条件で全層が [20016, 20028) に入り、
非整数では Plane 2, 3, 5 が [20004, 20016)、Plane 0, 1, 4 が [20016, 20028) に入った。
整数補正では境界で同一粒子が分かれ得るため、強制移動や隣接TFへの複製は行わない。

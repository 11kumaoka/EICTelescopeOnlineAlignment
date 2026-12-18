# Step 3　Hit同期の初期バッファ

[HitSynchronizer](../hit_buffer.py) は層別の [LocalClock](mxcr-local-time.md) と
[Calibration](hit-time.md) を所有する。入力はデコード済み MXCR、出力は共通の
整数 Window と元の LocalObservation。TF の区切りと MXTF 送信は後続工程で行う。
既存の Periodic Trigger 経路を変更していない。

## 利用契約

```python
from mosaixReplayer.hit_buffer import HitSynchronizer
from mosaixReplayer.hit_time import CalibrationConfig

cfg = CalibrationConfig(phase_tolerance=.25, timeout_s=10.)
sync = HitSynchronizer(cfg, audit=print, max_hold_s=10.)

def consume(batch):
    for row in batch.observations:
        # The original DATA or STATUS is available byte-for-byte.
        on_corrected(row.calibration_id, row.window, row.observation)
    for layer, record in batch.controls:
        on_control(layer, record)

for layer, record in decoded_streams:
    batch = sync.feed(layer, record)
    if not batch.accepted:
        retain_unaccepted(layer, record)
        break
    consume(batch)
    if sync.state in ('FAILED', 'RESYNCHRONIZING'):
        break
else:
    consume(sync.finish())  # all inputs ended
```

単一の呼び出し元が各層内の入力順を守る。待機中にも `poll()` を呼ぶ。
上例のコールバックは利用側で用意する。ヘッダーで各層の Window 幅を確認してから開始する。
`accepted` は今回の入力の受け取りを表す。False の場合は呼び出し側に原本が残る。
受理後の未出力レコードは `retained()` で到着順に参照できる。
同期前の保存はメモリ上であり、異常終了に備えた永続保存は別途必要。

- BUFFERING で全入力を保持し、最初の HEARTBEAT で CALIBRATING に進む。
  各層のローカル時刻が確定した時点で校正器にも観測を渡す。
  校正の対象外や Hot Pixel、Empty DATA、STATUS を含む元レコードを保持する。
- SYNCHRONIZED で確定オフセットを適用する。各層の
  `anchor − lag − offset` の最小値**未満**だけを解放する。
  境界と同番号の遅延 DATA が後で届き得る。補正後 Window 昇順、同値は元の到着順で渡す。
  先頭の負の共通 Window も残す。HEARTBEAT と Trigger は時刻付き DATA と混ぜず、
  controls にまとめる。同期後も同じ時計で復元し、新たな HEARTBEAT ごとに進める。
- 曖昧な校正、期限超過、上限超過は FAILED。補正前の出力はゼロ。
  DATA の同じ層・絶対 Window・全バイト一致を保留中に検知した場合や、
  時計の逆行・未解決が生じた場合も当該バッチを止める。同期後の時計異常は
  RESYNCHRONIZING に移行し、既出の観測を変更しない。
- 再開は外部で新しい入力区間を確認後、`new = sync.restart(start=...)` で行う。
  旧オブジェクトに未出力原本を残し、新しい Calibration ID で再校正する。
  層間のリセット時刻は自動推定しない。ID をまたぐ連続性は呼び出し側が管理する。
- 全層終了時の `finish()` は上限の確定した残りを解放する。
  未確定末尾があれば無理に flush せず、残りを一括保留して失敗する。

全層合計の既定上限は200万件、原バイト列192 MiB、最古の未出力入力の滞留10秒。
Python オブジェクトや出力バッチを含む RSS の上限ではない。
校正期限は CalibrationConfig の timeout_s で別に管理する。
時刻判定は協調的で、ブロッキング I/O の中断や送信先の ACK は対象外。
HEARTBEAT 欠損時の自動復旧、未解決原本の永続化は今後の課題。

## 検証

固定 EIC Docker で seed 1729、50 µs、2.5 kHz、Step 2.5 の非整数位相を使用した。
1層1 GTA。最初の1秒分を保留し、逆の層順で HEARTBEAT を投入した。
同期後に各層で STATUS 1件と DATA 3件を追加し、到着順を 20002、20001、20100 とした。
各レコードについて層、元ファイルオフセット、raw 全バイト、整数補正後の Window を比較した。
解放順も含めて一致し、成功ケースでは保留残量がゼロになった。

| 条件 | DATA＋STATUS 出力 | 制御レコード | Pixel Hit | 最大保留件数 |
|---|---:|---:|---:|---:|
| 6層・理想 | 120,024 | 12 | 29,598 | 120,006 |
| 6層・効率80%、ノイズ、Hot Pixel | 120,024 | 12 | 74,241 | 120,006 |
| 6層・さらに Empty 抑制 | 56,031 | 12 | 74,241 | 56,013 |
| 4層・同じ抑制条件 | 37,518 | 8 | 49,614 | 37,506 |
| 無ビーム・無ノイズ | 0 | 0 | 0 | 6 |
| ノイズのみ | 0 | 0 | 0 | 14,056 |

抑制前後とも (155,443) の47,614 Hit を保持した。校正で Hot Pixel と判断しても、
出力に使う原本は変えていない。無ビームとノイズのみでは全入力を保留した。
単体試験では遅延境界、負の時刻、初期保留後の継続、EOS、上限、時間切れ、
重複、逆転、再校正を確認した。実測での処理性能は未評価。

```bash
r=$(mktemp -d result/buffer.XXXXXX)
bash environment/run.sh python3 -B -m validation.check_hit_buffer "$r/buffer.json"
bash environment/run.sh python3 -B -m unittest discover -s mosaixReplayer/tests
bash environment/run.sh python3 -B -m unittest discover -s validation -p 'test_timeframe*.py'
```

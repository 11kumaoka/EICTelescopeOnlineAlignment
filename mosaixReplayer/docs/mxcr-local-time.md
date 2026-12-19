# Hit-based Time Synchronization — Step 1 ローカルWindowの復元

基点は `feature/mosaix-beamtest` の `8bb7551`。
[mxcr_local_time.py](../mxcr_local_time.py) は1層の観測だけを扱う。
Periodic Trigger を読まない場合と、ファイル中に存在する場合で同じ時刻を返す。
既存の MXCR Decoder はファイルの構造を引き続き検査する。
層間オフセット、TF 生成、送信モード切替は後続の開発対象とする。

## 実測で確認したこと

[既存 Decoder のレイアウト](mxcr.md) と [19:32:54 の実測調査](mxcr-193254.md) を参照。
両収録とも 40 MHz、2,000 cycles、1 Window = 50 µs。

- DATA は wrapper の Window16 と、Empty または各 Region の Window8 を持つ。
  Decoder は両者の下位8 bit、GTA、画素範囲を検査する。Hit ではチェックサムも検査する。
  TRU 非ゼロや不整合を自動補正しない。
- READOUT_STATUS は GTA ごとに現れる。先頭2 words の下位 byte が上位、下位の順で
  Window16 を構成し、wrapper と一致する。19:32:54 の Plane 0・2 と
  10:49:18 の Plane 0 では240または241 Window、19:32:54 の Plane 1・4 では
  220または221 Window 間隔を確認した。STATUS は DATA 列に割り込む。
  完了通知、全タイルの同時刻到達、欠損なしの保証には使用しない。
- HEARTBEAT は `<HHIQ` の16 bytes。最初の sync64 は20,003、以降の差は
  20,000 Window（1秒）。field16 は0。counter32 は値が変化し得るが同期には使わない。
  `sync64 - 1` を層内の絶対 Window と扱う既存規約は、連続 DATA の個数と整合した。
  有効ビット幅、リセット信号、STATUS 上位 byte の意味はハードウェア仕様として未確定。

## 復元規約と制約

```python
from mosaixReplayer.mxcr_local_time import LocalClock

clock = LocalClock(layer=0, audit=print, lag=4)
for record in decoded_records:
    for obs in clock.feed(record):
        consume(obs.layer, obs.epoch, obs.window, obs.record, obs.late)
clock.finish()
```

各層に別のインスタンスを用意し、各 feed のイテレーターを最後まで消費する。
出力には元のレコードとオフセットを保持する。時刻は同じ層・同じ epoch の中でだけ比較する。

1. 到着順で次の HEARTBEAT まで保存する。前回と今回の絶対値を A、B とすると
   候補範囲は `[max(0,A-lag),B]`。最初の下限は0。次の HEARTBEAT を超える未来の
   レコードは先着しないと仮定する。Trigger は件数のみ記録する。
2. その範囲に Window16 と合同な候補が1件の、単調に進む STATUS を GTA ごとに抽出する。
   DATA の下限を同一 GTA の直前 STATUS − lag、上限を直後 STATUS + lag でさらに絞る。
   Window16 の候補が0件または複数なら元の値を保持した監査を出し、時刻を付与しない。
   範囲内の Window8 候補も数え、複数なら検査済み wrapper が必要だったと集計する。
   上位 byte の推定補正はしない。今回の確定 DATA は全て Window8 でも一意だった。
3. 8 / 16 bit の周回は確定した時刻の最大値が属する周期の差で数える。
   層・GTA・種別の履歴を分け、Zero Suppression の長い空白から Empty を合成しない。
   最大値より古い DATA は許容範囲内なら遅延として記録し、最大値を戻さない。
   同一 Window の別パケットは監査して保持する。STATUS の逆転、許容外の逆転や範囲外は棄却する。
   既定 lag=4 は試験条件で、ハードウェアが保証する遅延ではない。
4. 生の同一 GTA・同一種別で前進差が半周以上なら `backward_or_gap` と記録する。
   抑制による長い空白でも発生し得るため、それだけで逆転やリセットを確定しない。
   HEARTBEAT が逆行した場合は当該区間を未解決とし、その後の出力も停止する。
   外部でリセットを確認した場合だけ `reset(offset=...)` で新 epoch を開始する。
   観測だけでは短い逆転と遅延、無通知のリセットと周回を常に識別できるわけではない。
5. 最後の HEARTBEAT より後は上限がなく、終了時に件数と先頭・末尾オフセットを
   `unbracketed_tail` に残す。既定の上限は層ごとに300,000件または元バイト列32 MiB。
   超過時は監査後 BufferError とし再開には明示的なリセットが必要。
   Python オブジェクトのメモリは元バイト数に含まれない。

**後続工程への制約**　最初の確定まで実測で約1秒分の入力が必要。
100 ms のキャリブレーション区間を選んでもこの待ち時間がある。
校正処理時間とアンカー待ち時間は別に計測し、1,000 ms 固定のタイムアウトを前提にしない。

## 固定 EIC Docker での検証結果

19:32:54 の各ファイル先頭から第7 HEARTBEAT まで、Window 0〜140001 を検査した。
検証器だけが DATA 通番を有効 GTA 数で割って正解とし、GTA の欠落と重複も検査した。
この範囲では Trigger 6,137件を無視した。全層で Window16 の周回を2回ずつ通過した。

| Plane | 確定DATA | 確定STATUS | 未解決 | 最大保留件数 |
|---|---:|---:|---:|---:|
| 0 | 1,680,024 | 7,008 | 0 | 241,032 |
| 1 | 1,540,022 | 7,007 | 0 | 221,023 |
| 2 | 1,680,024 | 7,008 | 0 | 241,032 |
| 4 | 1,540,022 | 7,007 | 0 | 221,023 |
| 合計 | 6,440,092 | 28,030 | 0 | |

10:49:18 の Plane 0 は Empty DATA のない別収録。全ファイルで Trigger 51,172件を無視し、
42回目の HEARTBEAT まで DATA 448,356件、STATUS 42,000件を確定。
以後の DATA 10,040件、STATUS 948件は上限がなく保留のまま終了した。
この収録では連続 DATA 数による正解照合はしていない。

別途、逆転候補9ケース×6層の54抜粋で、生カウンタの逆転候補17件
（Plane 3 の4件と Plane 5 の13件）が独立ラベルと一致した。
判定後にケース名・層・バイト位置・GTA・前後値を照合した。
途中から始まる抜粋で絶対時刻を補完していない。17件はハードウェア故障の確定数ではない。

回帰試験は Replayer 112件（新規11件を含む）、シミュレーション27件が成功。
無 Trigger、Trigger 値変更、周回、抑制、遅延、逆転、重複 STATUS、上位 byte 不整合、
確認済みリセット、候補不定、保留上限を含む。

## 再現手順

```bash
mkdir -p result
d=$(mktemp -d result/local-clock.XXXXXX)
docker run --rm --platform linux/amd64 -v "$PWD:/work" -w "/work/$d" \
  -v "$HOME/Downloads/MOSAIX_20261217_193254:/capture:ro" \
  -v "$HOME/Downloads/plane0_20261217_104918.mxcr:/sparse.mxcr:ro" \
  -v "$HOME/Downloads/MOSAIX_20261217_193254_WindowID_reversal_6planes.zip:/cases.zip:ro" \
  eicweb/eic_xl@sha256:67c914295a92396040c3051360d70786df9c1ee8458264ad0b83cd1a8ccf3d05 \
  bash -lec '
    cd /work
    d=$1
    for i in 0 1 2 4; do
      python3 -B -m validation.check_mxcr_local_time "/capture/plane${i}_20261217_193254.mxcr" \
        --layer "$i" --dense --heartbeats 7 --audit "$d/$i.jsonl" >"$d/$i.json"
    done
    python3 -B -m validation.check_mxcr_local_time /sparse.mxcr --layer 0 \
      --audit "$d/sparse.jsonl" >"$d/sparse.json"
    python3 -B -m validation.check_mxcr_reversals /cases.zip
    python3 -B -m unittest discover -s mosaixReplayer/tests
    python3 -B -m unittest discover -s validation -p "test_timeframe*.py"
  ' testbench "$d"
```

# MXTF の ZeroMQ 通信試験（Step 6-3a）

内部検証用の 1 対 1 通信。NestDAQ との最終仕様は未確定。
`MosaixZmqTransport` が既存の `MosaixTimeframeSerialization` と
`TelescopeZmqTransport` を接続する。MXTF 自体には通信情報を追加しない。
既存の `MosaixTimeframeSender` 実行ファイルは引き続き ETFB 用。

## 送受信

`MosaixZmqReceiver(endpoint)` が REP を bind し、
`MosaixZmqSender(endpoint, streamId)` が REQ で connect する。
各 `send(tf)` が 1 TF を 1 件の DATA として送信し、最後に `endStream()`
で EOS を送る。両端とも ETZ1 v3 を使用する。

各メッセージは既存の 32 byte ヘッダーと payload の 2 フレーム。
ヘッダーは ETZ1（4 byte）、version（2）、kind（1）、encoding（1）、
stream ID（8）、sequence（8）、payload バイト数（8）の順で、多バイト整数は
ビッグエンディアン。payload は既存の FlatBuffer バイト列をそのまま使う。

| kind | encoding | sequence | payload |
| --- | --- | --- | --- |
| DATA (1) | MXTF (3) | 0 から N−1 | 1 個の MXTF、Hit が 0 件でも必須 |
| EOS (2) | none (0) | N | 0 byte |
| ACK (3) | none (0) | 対応する DATA または EOS と同じ | 0 byte |

`receiveNext()` は受信バイト列を含む `wire` とデコードした `timeframe`
を返す。EOS のときだけ `timeframe` は空になる。DATA では既存 Decoder で
構造、識別子、必須項目、Hit 座標を検証する。送受信の両端で
`timeframe_id == sequence` を要求する。ETFB (1) と EMIL (2) は
既存の通信で引き続き使用できるが、MXTF 専用受信側では拒否する。

**ACK は検証済みメッセージの受信確認であり、EICrecon での再構成完了を意味しない。**
送信側は毎回 ACK を待つ。受信側は次の受信時に直前の DATA の完全一致再送を
再 ACK し、二重に引き渡さない。欠番、同一 sequence で異なる内容、不正な
DATA は ACK せず例外で終了する。EOS 受信後は受信ループを終了する。
EOS の ACK 消失後の再応答や再接続時の再開はこの試験の対象外。

CTest の `MosaixZmqTransportTest` は TCP ループバックで両端と
不正なリクエストへの応答を検証する。

## EICrecon の親 Timeslice 入力（Step 6-3b）

`mosaix-mxtf-ack:` は MXTF 専用の REP 入力。従来の `mosaix-tf-ack:`
は引き続き ETFB v2 用。どちらも既存の受信 worker、容量上限付き FIFO、
timeout 後の再試行、EOS 件数照合を使う。MXTF は worker 内で一度だけ
デコードして検証後に ACK を返す。キューにはデコード済みの TF と
transport 情報を渡す。ACK 時点ではキュー投入や JEvent 生成は未完了の場合がある。

`Emit` は空 TF も含めて DATA ごとに親 Timeslice を 1 件作る。
`EventHeader` と `MosaixRawHits` は PODIO Frame に格納し、
`MosaixTimeframeInfo` は同じ親 JEvent に挿入する。Event Number は TF ID。
Trigger ID と Sub-window tick は不要。Hit の順序と重複を保ち、同じ添字の
Info に TF 相対 Window 番号、公称開始時刻、幅を保持する。
開始時刻が int32 の ps 範囲を超える場合、RawTrackerHit の時刻は既存の
変換規約で INT32_MIN となるため、正確な時刻には Info を使う。

| telescope_zmq_source パラメーター | 既定値 | 用途 |
| --- | ---: | --- |
| run_number | 0 | EventHeader と JEvent の Run Number |
| integration_window_ps | 50000000 | 公称積分幅（50 µs） |

監査用の文字列 `run_id` は Run Number と独立。ready、progress、EOS に
`payload_encoding=mxtf-flatbuffers` を記録する。ready と EOS には
`flatbuffer_identifier=MXTF` を記録し、ETFB の schema version は付けない。
EOS の件数は EventSource が発行した件数。処理結果は親 audit で確認する。

### 最小起動例

固定 EIC Docker 内で、リポジトリ直下から実行する。下記の build は
`TELESCOPE_BUILD_STREAMING_SERIALIZATION`、`TELESCOPE_BUILD_ZMQ_TRANSPORT`、
`TELESCOPE_BUILD_ZMQ_EVENT_SOURCE`、`BUILD_TESTING` を ON にしたもの。

```bash
d=build/mosaix_step62
cmake --build "$d" --target TelescopeStreaming MosaixParentAudit MosaixMxtfTestSender
export JANA_PLUGIN_PATH="$PWD/$d:$JANA_PLUGIN_PATH"
r=$(mktemp -d result/mxtf.XXXXXX)
eicrecon -Pplugins_to_ignore=default -Pplugins=log,TelescopeStreaming,MosaixParentAudit \
  -Pnthreads=1 -Pmosaix_audit:output="$r/parents.jsonl" \
  -Ptelescope_zmq_source:run_number=42 -Ptelescope_zmq_source:run_id=plain \
  -Ptelescope_zmq_source:ready_file="$r/ready.json" \
  mosaix-mxtf-ack:tcp://127.0.0.1:5569 &
pid=$!
"$d/MosaixMxtfTestSender" tcp://127.0.0.1:5569
wait "$pid"
wc -l "$r/parents.jsonl"
```

検証用 Sender は 4 TF と EOS を送る。親 audit の JSONL は既存の 6 項目に
MXTF の Hit 別 Window 情報を加え、Alignment が有効なら最後に
`[input_sequence, version]` を加える。複数 worker の出力は Event Number で照合する。

### Alignment を含む実 EICrecon 試験

[補正対応の ACTS geometry provider](../../docs/ONLINE_ALIGNMENT_CHECKPOINT.md#実-eicrecon-への接続)
と `TELESCOPE_BUILD_MOSAIX_SPLITTING=ON` の `TestbenchBarrelMetadata` を用意する。
ホストから、provider にこの worktree 内のライブラリの相対パスを指定する。

```bash
r=$(mktemp -d result/mxtf-alignment.XXXXXX)
bash environment/run.sh python3 -B -m validation.check_mxtf_parent \
  --build build/mosaix_step62 --aligned-provider "$provider" --output "$r/check"
```

この試験は `MosaixSplitting:eventAlignment=1` と既存の correction 設定を使い、
TF 2 から layer 4 の tile 0 を Global Y に 0.005 mm 動かす設定で、親に
割り当てられた version を検証する。1 worker は既定の 50 µs、4 worker は
25 µs。別プロセスで破損 DATA の ACK 不成立と EventSource の異常終了も確認する。

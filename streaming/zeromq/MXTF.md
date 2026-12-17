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

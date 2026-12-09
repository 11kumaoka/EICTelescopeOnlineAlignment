# Receiver-first Run Control（Phase 1）

このインターフェースは、外部のZeroMQ Senderから下流だけを運用します。Physics
simulation、misalignment生成、hardware readout、Senderの起動・停止は対象外です。
Run Controlが所有するのは、EICrecon、ZeroMQ Receiver、ROOT出力、Mille
Collector、EOS後の検証、および設定時のPede/Geometry candidate生成です。

Phase 1には次の制約があります。

- protocolはacknowledged v3、Sender/Receiverは1対1です。
- 1 streamは1個のexact Alignment Batchです。
- `threads=1` とし、入力順、ROOT順、Mille record順を同一に保ちます。
- `jana:nevents` は使用せず、外部SenderのEOSだけを正常終了境界にします。
- Geometryはrun中に変更しません。生成したcandidateも自動適用しません。
- CLI単体のStopとforce stopは未実装です。Web APIのgraceful Stopはprocessへsignalを
  送らず、外部Senderにexact Batch境界と最終EOSを要求します。SIGINT/SIGTERMは
  `interrupted` であり、成功ではありません。
- ZeroMQ transportには認証・暗号化がないため、TCPは外部公開しないprivate
  Docker networkだけで使用します。
- 外部SenderとReceiverは、同じTelescope FlatBuffers wire schemaおよび同じ
  EDM4hep/EDM4eic PODIO collection schemaでbuildする必要があります。運用時は同じ
  container imageまたは同一のbuild artifact一式を使用してください。

## 1. Build

fresh cloneでは、既存のMille/Pede dependency setupを完了してから、同じprefixを
configure、build、runtimeで使用してください。Run Controlの標準build directoryは
`build/streaming_integration` です。

```bash
cmake -S localDetEICrecon/experimental/telescope \
  -B build/streaming_integration \
  -DCMAKE_BUILD_TYPE=Release \
  -DTELESCOPE_BUILD_MILLE_PROBE=ON \
  -DTELESCOPE_BUILD_STREAMING_SERIALIZATION=ON \
  -DTELESCOPE_BUILD_ZMQ_TRANSPORT=ON \
  -DTELESCOPE_BUILD_ZMQ_EVENT_SOURCE=ON
cmake --build build/streaming_integration -j2
ctest --test-dir build/streaming_integration --output-on-failure
```

以降のコマンドは、EICrecon、ROOT/PODIO、Mille/Pedeを読み込める同じcontainer内で、
repository rootから実行します。外部Sender用containerは、Receiver containerと同じ
private networkに接続してください。

## 2. Input identityを先に確定する

現在のPhase 1は、開始前にexact event数とcanonical `expected_data_id` が既知である
ROOT replayを対象にします。既存のPODIO ROOTについて次を実行します。

```bash
python3 -B -m calibration.run_control identify-input \
  --root path/to/channels.root
```

出力の `events` を `accepted_tracks_per_batch` に、`expected_data_id` を同名の設定値に
使用します。このIDは、順序付きEventHeaderのrun/event番号と、各
`TelescopeChannels` hitの `cellID`、`charge`、`timeStamp` から計算されます。
既知のrun番号を同時に検証する場合は `--expected-run-number NUMBER` を追加し、
configurationの `reconstruction.expected_run_number` にも同じ整数を設定します。

未知長のhardware streamに仮のhashを設定してはいけません。事前にcanonical identityを
確定できないrunは、このPhase 1のPede/Geometry candidate契約には投入しません。

## 3. Run configuration

exampleを `result/` 以下の新しい設定ファイルへコピーし、placeholderだけを実際の値へ
置換します。exampleそのものは編集しません。

```bash
cp calibration/config/receiver_run_example.json result/receiver_run_0001.json
```

主な設定は次の通りです。

- `run_id`: 64文字以内の運用識別子。
- `bind_endpoint`: Receiver containerがbindする固定endpoint。
- `advertised_endpoint`: 外部SenderがDocker DNSでconnectするendpoint。
- `geometry`、`alignment_config`: repository-relativeの入力。configure時にsnapshotされます。
- `accepted_tracks_per_batch`: `identify-input` が返したevent数。
- `expected_data_id`: `identify-input` が返したSHA-256。
- `post_eos.action`: 初回は `verify_only` を推奨します。検証後に
  新しいrunを `pede_candidate` でconfigureすると、Pedeと未適用Geometry candidateまで
  実行します。configure済みmanifestは変更しません。

`tcp://0.0.0.0:5555` はcontainer内のbind addressです。hostへport publishせず、
`tcp://eicrecon:5555` の `eicrecon` をprivate network上のservice名またはaliasに
合わせてください。

## 4. Configure

run directoryは必ず未使用の `result/` 子directoryにします。

```bash
python3 -B -m calibration.run_control configure \
  --run result/receiver_run_0001 \
  --config result/receiver_run_0001.json
```

configureはprocessを起動しません。Geometry、alignment config、build/runtime、
実装sourceとdata identityを固定し、入力をsealします。

## 5. Receiverを先に起動する

Receiver containerのterminalでforegroundのまま実行します。

```bash
python3 -B -m calibration.run_control start \
  --run result/receiver_run_0001
```

Run Controlは次の順で起動します。

1. derivative gateを検証する。
2. Mille Collectorを起動し、bind済みready receiptを確認する。
3. EICreconと `TelescopeZmqEventSource` を起動する。
4. EventSourceの実際のbind完了を確認する。
5. `control/receiver-ready.json` をno-replaceで公開する。

別terminalから状態を確認できます。

```bash
python3 -B -m calibration.run_control status \
  --run result/receiver_run_0001
```

`state=receiver_ready` と `receiver.connect_endpoint` を確認してから外部Senderを開始します。
この状態は「bind完了」を意味し、Sender接続済みやevent処理完了を意味しません。
`status` はdurable receiptから得た最後の確認状態であり、heartbeatではありません。controllerを
強制停止した後は古い `receiver_ready` が残り得るため、再開前に記録済みprocessも確認します。
`receiver` にはmachine-readableな互換性情報として
`payload_encoding=telescope-flatbuffers`、`timeframe_wire_schema_version=1`、
`event_header_podio_schema_version`、`raw_tracker_hit_podio_schema_version` も含まれます。
外部Senderはこれらと同じschemaで生成したpayloadだけを送信してください。異なる
PODIO schemaの旧Sender binaryは、eventを公開せず明示的なrun failureになります。

既存ROOT Senderを使う場合の例です。hardware Senderは同じack-v3 DATA/EOS契約に従います。

```bash
build/streaming_integration/streaming_zeromq/TelescopeZmqSender \
  tcp://eicrecon:5555 --root path/to/channels.root 30000
```

SenderのEOS ACKはtransport受領確認です。run完了はRun Controlの最終receiptで確認します。

## 6. EOS後の完了と検証

EOS受信後、Run ControlはJANA drain、ROOT close、Mille EOS、EICreconとCollectorの終了を
待ちます。その後に次を照合します。

- EOS sequence、JEventへ変換済みDATA数、ROOT event数。
- EventHeaderのrun/event順序。
- `TelescopeChannels` のhit値と順序、およびcanonical data ID。
- Tracking auditとMille auditのaccepted track数、event順、10 scalar measurements。
- Collectorのdurable Batch、公式Mille decode、Geometry/config/model/data ID。

すべて成功した場合だけ `completed.json` が公開されます。

```bash
python3 -B -m calibration.run_control verify \
  --run result/receiver_run_0001
```

`pede_candidate` の場合もGeometryは `activated:false` のcandidateとして保存されます。
次のcorrectionでは新しいGeometry、新しいEICrecon/Collector、および明示的なデータ再送が
必要です。同じprocessへのhot applyは行いません。

## 7. Statusと障害時の扱い

terminal receiptは次のいずれかです。

| Receipt | 意味 |
| --- | --- |
| `completed.json` | ROOT/Mille/設定されたPede処理まで検証済み |
| `quality-blocked.json` | ROOT/Milleはseal済みだが、Pede等の品質gateがcandidateを拒否 |
| `failure.json` | protocol、process、identityまたは成果物integrityの失敗 |
| `interrupted.json` | operator signalによる中断。正常EOSではない |

EOSが来ない間のDATA idleは正常待機です。自動的にrunを完了させません。中断時もpartial
artifactとログを保持し、同じrun directoryを上書き再利用しません。

controllerが強制終了され、全ての記録済みprocess groupが停止していることをoperatorが
確認した場合だけ、理由を記録してguardを回復できます。

```bash
python3 -B -m calibration.run_control recover-lock \
  --run result/receiver_run_0001 \
  --reason "all recorded child processes inspected and stopped"
```

CLIを直接使う場合、成功扱いの `stop` commandはありません。Web Run ControlはこのCLIを
変更せず、独立したHTTP control planeでgraceful Stop要求を公開します。Stopはsignalを
送らず、外部Senderがexact Batch境界までDATAを完了して最終EOSを送るまで待機します。
状態machine、外部Sender契約、APIとGUIの操作は
[`WEB_RUN_CONTROL.md`](WEB_RUN_CONTROL.md)を参照してください。

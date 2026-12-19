# MOSAIX Run Control — Step 2a

対象は MXTF ACK v3 入力の EICrecon の Configure、Start、状態参照、外部 EOS 終了と出力検証。既存 SVT の
[Run Control](RUN_CONTROL.md) と API、設定、保存領域を分離する。
Sender、Builder、Pede、品質評価、Web Server は管理しない。

## 操作

リポジトリ直下で実施する。設定例は [mosaix_run_example.json](../calibration/config/mosaix_run_example.json)。
入力設定ファイル名はカレントディレクトリ基準、設定内の相対パスはリポジトリ基準。
固定 Docker 内のパスで保存するため同じマウント構成で参照する。

```bash
unset TESTBENCH_IMAGE TESTBENCH_CONTAINER TESTBENCH_PLATFORM
export MILLEPEDE_PREFIX=/work/external/current
rc=(bash environment/run.sh python3 -B -m calibration.mosaix_run_control)
cfg=calibration/config/mosaix_run_example.json
"${rc[@]}" configure "$cfg"
# 表示された run_id を id に設定
"${rc[@]}" status result/mosaix-runs "$id"
# 意図的に同じ Run Number を再処理する場合のみ
"${rc[@]}" configure "$cfg" --reprocess-of "$id"
```

CLI は JSON を返す。GUI 側も calibration.mosaix_run_control の
`configure(config_file, reprocess_of=None)` と `status(output_directory, run_id)`
を利用できる。入力不正・破損は ValueError、重複は FileExistsError、ロック競合は
BlockingIOError、書き込み失敗は OSError として扱う。競合後は状態を確認する。

## 入力と既存パラメータの対応

| 設定 | 解決先と制約 |
| --- | --- |
| run_number | telescope_zmq_source:run_number → EventHeader。運用上 1〜2147483647 の整数 |
| 自動生成 run_id | telescope_zmq_source:run_id。受信記録、Snapshot、ディレクトリ名に共通 |
| geometry.config / pose | geometry.mosaix の JSON と姿勢名。ACTS メタデータ付き XML を生成し dd4hep:xml_files に固定。任意の外部 XML は受け付けない |
| endpoint | mosaix-mxtf-ack: に続く TCP bind アドレス。IPv4 または * と 1〜65535。ポート競合は実際の bind 時に検出 |
| active_layers | MXTF activeLayerMask の期待値をビット和で保存。0〜5 の異なる 3〜6 層。受信側に上書き用の JANA 設定はない。受信後に Monitoring ROOT で照合 |
| workers | nthreads。運用範囲 1〜256 |
| clustering | MosaixSplitting:MosaixHitReconstruction:enableClustering |
| unfolder | mosaix_split_timeframes=1。MosaixTimeframeSplitter:min_track_hits は 3〜有効層数、search_window_range は非負 |
| tracking | mosaix_seed_tracks=1、MosaixTracking:MosaixCKF:Chi2CutOff に正の chi2_cut_off |
| alignment | MosaixSplitting:eventAlignment=1、MosaixMille:versioned=1、acceptedTracksPerBatch と diagnostics。採用条件は既存のまま |
| monitoring | MosaixMonitoring:trackEnabled=1、referenceLayer は有効層、snapshotEnabled は snapshots |
| output_directory | 共通の保存ルート。直下に Run ID ごとの新規ディレクトリを作成。既存 Run 内への入れ子は禁止 |

既存の静的 Geometry 検証と同様に Alignment Context を初期化するため、
telescope_zmq_source の alignment_volume に L4 の先頭センサーを指定し、
alignment_global_y_mm=0、alignment_first_sequence は uint64 最大値とする。
JSON 経由の桁落ちを避けるため境界値は十進文字列。運転中の補正切替や
自動適用は行わない。Active Layers を減らしても Geometry は全6層を保持する。
将来の方式追加時は manifest の schema と各設定グループを拡張する。
未定義キーや重複キーは黙って無視せず拒否する。

## 保存と障害時の扱い

同一の実体ディレクトリ内に run-番号- で始まる予約があれば通常の Configure を拒否する。
別ルートや退避・削除済みの履歴は対象外。同じ番号の再処理には同じルート内の
検証可能な configured / completed / failed Run ID が必要。元 ID を reprocess_of に記録する。
Run ID は run-番号-UUIDv4（ハイフンなし）。同一ルート内は排他的 mkdir で衝突時も
上書きを防止する。独立したルート間の一意性は UUID に依存する。

- manifest.json は確定設定、解決済み JANA 設定、入力 resource、期待マスク、成果物の相対パス、入力 SHA-256 を保持する。
- geometry.json と geometry.xml は入力と解決結果。environment.json は Configure 時点の Git HEAD、制御コードと provider の SHA-256、Docker イメージ、Python、OS、EICrecon パス、Mille prefix を記録する。Start 時に runtime.json も記録し、固定イメージ・provider・実行パスを照合する。
- state.json は Run ID、番号、UTC 日時、状態、manifest の SHA-256 を保持する。確定済み Run の編集 API は設けない。
- eicrecon.log、ready/progress/eos.json、children.jsonl、tracks.jsonl、標準10コレクションの reconstructed.root、monitoring.root、snapshots/、mille/、termination.json、verification.json はConfigure 時は保存先のみ予約し、Start 以降に生成する。プラグインが新規作成する出力は事前に作成しない。

ローカル POSIX ファイルシステム上で保存ルートの flock を使用し、Configure は排他、
status は共有とする。JSON は同じディレクトリ内の一時ファイルを fsync 後に
os.replace し、親ディレクトリも同期する。最後に state.json を公開する。
途中で終了した場合はディレクトリ名から status で incomplete と確認できる。
不完全な予約は自動削除しない。調査・保全後に別ルートで再設定できる。
破損時には検証エラーを返す。ハッシュは偶発的な破損検出用で、外部からの改ざんに対する署名ではない。

## 試験

```bash
bash environment/run.sh python3 -B -m unittest -v validation.test_mosaix_run_control
```

全体の試験手順は [MOSAIX Testbeam](MOSAIX_TESTBEAM.md) を参照。
既存 validation discovery に新規試験も含まれる。Operator Stop、Graceful Shutdown、ACK 済み TF の Drain は実装対象外。

## Start と Status

[ビルド手順](MOSAIX_TESTBEAM.md) の build/step1、result/libalgorithms_tracking.so、
external/current を使用する。Step 1b の固定 Docker で Configure した Run も、
同じマウント・provider と整合する場合はそのまま起動できる。Start は入力設定や
外部 Geometry の編集を取り込まない。保存した Geometry JSON から XML を再生成して
照合し、全 JANA パラメータ、入力 resource、マスク、出力先を再計算する。
イベント分割・Tracking・Mille を必須にしており、最小ヒット数が Active Layers
を超える場合や対応パラメータの不一致は拒否する。4層では6層の採用条件を緩和しない。

通常は前述のホスト側 rc 配列を使い、次のコマンドで終了確認まで待機する。

```bash
"${rc[@]}" start result/mosaix-runs "$id"
```

複数の CLI を同じコンテナで使う場合は、別端末で次のようにコンテナを維持する。
表示された hostname が通常の Docker の短いコンテナ ID。起動時は
TESTBENCH_CONTAINER、TESTBENCH_IMAGE、TESTBENCH_PLATFORM を unset し、
MILLEPEDE_PREFIX=/work/external/current を export しておく。

```bash
bash environment/run.sh bash -ec 'hostname; exec sleep infinity'
```

操作端末で cid に表示された ID、id に Configure で取得した Run ID を設定する。
次の配列は Docker 内のログイン環境で CLI を呼び出す。終了検証が完了するまで
コンテナを維持する。短命な docker run --rm では --detach を使用しない。

```bash
inside=(docker exec "$cid" bash -lc 'cd /work && exec python3 -B -m calibration.mosaix_run_control "$@"' rc)
"${inside[@]}" start result/mosaix-runs "$id" --detach
"${inside[@]}" status result/mosaix-runs "$id"
```

外部 Sender は独立に起動する。設定例の 127.0.0.1 は同一ネットワーク名前空間専用。
別コンテナの Sender にはプライベートネットワーク上の到達可能なアドレスを用い、
Receiver を適切なインターフェースに bind する。外部にポートを公開しない。

| 状態 | 意味 |
| --- | --- |
| configured | 設定確定済み、未起動 |
| starting | 起動権を取得。receiver 記録の存在だけでは受信準備を保証しない |
| running | プロセス生成後に ready.json の schema、PID、Run ID、番号、endpoint、MXTF、ACK v3 が一致 |
| verifying | EICrecon が終了コード0で終了し、外部 EOS 記録を確認。別プロセスで ROOT 読み戻し中 |
| completed | TF 識別子、子イベント、PODIO、Monitoring、Alignment の検証に成功 |
| failed | 実行失敗、受信記録不一致、EOS 不足、出力検証失敗など |
| incomplete | Configure 未完了、監督プロセス消失、または受信プロセスを確認できない状態 |

--detach の戻り値は起動受付を示す。Sender は running と identity_verified=true
を確認してから送信する。Status は Run ごとの flock、hostname、Linux の boot ID、
PID namespace、プロセス開始 tick、Receiver の実行ファイルとコマンドラインの
ハッシュを使う。別 namespace では保存状態と identity_verified=false を返す。
PID だけを使った操作や、無通信時間による異常判定はしない。監督プロセス消失時は
状態ファイルを上書きせず incomplete を報告する。再起動は同一 Run に対して行わない。

termination.json は終了コードと終了理由、verification.json は読み戻したイベント数、
トラック数、Mille の採用数・完全バッチ数・残数を記録する。外部 EOS は既存の
Receiver が発行した eos.json を照合する。Receiver の ACK 送信と TF 完了の対応は
以下の監査で確認する。未完成 Mille バッチは採用済みの
残りとして保存し、完全バッチとは区別する。Pede によるフィットや Geometry の
自動切替は行わない。

## 外部 Sender を使う結合試験

```bash
bash environment/run.sh python3 -B -m validation.check_mosaix_run_control \
  result/step2a-new --simulation result/e2e/small/built/frames.jsonl \
  --measured result/step1a/frames.jsonl
```

出力先は新規ディレクトリを指定する。Simulation は EOS 行付き、実測は TF のみの
JSONL を使う。テストドライバが別プロセスの既存 MosaixMxtfSender に入力を渡す。
Run Control 自身には送信機能を持たせない。

## Step 2a の TF 監査

固定 EIC イメージで `cmake --build build/step1 -j2` を再実行する。
Step 1b/1c の frozen manifest の物理設定を維持し、Start 時に監査用パラメータを
runtime.json の audit_parameters に追加する。旧版プラグインで必要な記録が
得られない場合は正常完了としない。過去の completed Run は当時の判定を維持する。

### 受付と ACK

従来は MosaixZmqReceiver::receiveNext が復号・検証・ACK を終えてから
ReceiverWorker が FIFO の空きを待っていた。現在の EICrecon の MXTF 経路では
receivePending で検証済み DATA を受け取り、容量制限付き FIFO への登録に成功した
時点を受理とする。FIFO が満杯の間は ACK を保留する。送信と JANA 側の取り出しは
並行できる。登録拒否・例外では ACK を送らない。送信が失敗しても登録済み項目を
取り消さず、受信エラーをその後ろに置いて Run を失敗させる。正常 EOS を代替生成しない。

既存の ETZ1 v3 では REQ 側が ACK 待ちタイムアウト時に同じ要求を再送する。
REP 側は直前に ACK した DATA とヘッダ・全ペイロードが同じ場合だけ再 ACK する。
再配送はしない。同じ Sequence の異なる内容、飛び番号、Stream ID 変更、
Sequence と TF ID の不一致は拒否する。既存の単体 Receiver と SVT で使用する
受信 API は維持した。EOS は DATA 件数に含めない。

### 記録の読み方

| 記録 | 判定に使う情報 |
| --- | --- |
| transport.log | 1行に段階、Stream ID、Sequence、TF ID。queued と accepted は同じ登録成功を示す。ack は初回送信成功、reack は再送への応答、ack_failed は初回送信失敗 |
| emitted / finished（同ログ） | JEventSource::Emit 成功時と JANA の親 Timeslice の FinishEvent 通知。処理順は任意 |
| parents.jsonl | Unfolder が判定した inputSequence、tfID、必要な子の数。子 0 件も記録 |
| monitored.txt | 親の Run Number、TF ID、Alignment Version |
| children.jsonl / tracks.jsonl | 子の識別子、Tracking と Alignment 選別結果 |
| mille/events.jsonl | 子ごとの採用記録。採用 0 件でも子を照合 |
| reconstructed.root | 標準 PODIO を再読込し、MosaixPhysicsEvent の inputSequence、tfID、eventID と Track 数を照合 |

1 Run に 1 Stream、Sequence は 0 から連続し、MXTF の TF ID は Sequence と
等しい。EOS にある Stream ID を全行で共有し、この制約を検査した上で Sequence
を一時 DB のキーとする。Stream ID のない下流の記録は同じ Run 内の親に結合する。
子はさらに eventID を使う。入力の総数だけで合否を決めない。各段階で重複を拒否し、
EOS Sequence 未満の全 TF を照合する。親ごとに必要な子の数を N とし、
各子の全段階に 0 から N−1 までの ID が一度ずつ現れることを確認する。
最後に監視 ROOT、Snapshot、Mille バッチと終了コードを含めて正常終了を判定する。

子が 0 件の TF も親の監視、Unfolder 記録、FinishEvent が必要。
Run 全体で Physics Event が 0 件なら固定版の標準 Writer は podio_metadata のみの
ROOT を生成する。0 TF では Snapshot の発行契機がないので latest.json を要求しない。
monitoring.root の検証は常に実施する。

verification.json の tf_audit に各段階の照合件数、子 0 件の TF 数、再 ACK 回数、
完了順が直前より小さくなった回数を記録する。ack_identity_verified と
receiver_ack_verified は Receiver 側の確認。Sender 側の受信は Run Control からは
観測できないため sender_ack_verified=false とする。結合試験では独立の Sender が
ACK 検証後に残した *.sender-acks を試験側で全件照合する。

### 適用範囲と試験

Receiver 内には全履歴を保持せず、監査ログはバッファ付きで出力する。
終了後の検証は一時 SQLite DB（ページキャッシュ目標 4 MiB）を使用する。
ディスク使用量は TF と子の数に比例する。正常 EOS 時の監査であり、
プロセス強制終了や電源断後の永続 Queue・再実行保証、Operator Stop、Drain は対象外。

```bash
ctest --test-dir build/step1 -R 'MosaixQueueBoundaryTest|MosaixZmqTransportTest' --output-on-failure
python3 -B -m unittest -v validation.test_mosaix_tf_audit
```

境界試験では実際の REQ/REP と同じ登録・応答処理を使い、登録拒否、登録例外、
ACK 送信例外、ACK 直後の監査例外を注入する。結合試験には実測の複数子 TF、
空 TF、ヒットありで子 0 件、DATA なしの外部 EOS を含む。

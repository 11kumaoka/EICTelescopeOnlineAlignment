# MOSAIX Run Control — Step 3

対象は MXTF ACK v3 入力の EICrecon の Configure、Start、状態参照、外部 EOS または Operator Stop による終了と出力検証。既存 SVT の
[Run Control](RUN_CONTROL.md) と API、設定、保存領域を分離する。
[Web GUI の起動と運転手順](#web-gui) からも同じ CLI の Run を操作できる。
[実測オンライン補正](MOSAIX_MEASURED_ONLINE.md) を選ぶと Run 中に Pede と独立標本による検証を行う。Fit only を有効にした Run では出力検証後に Pede も一度起動する。
Sender、Builder、NestDAQ、Monitoring Dashboard は独立して運用する。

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
| max_raw_hits_per_tf | MosaixTimeframeSelection:max_raw_hits_per_tf。0〜2147483647 の整数。省略時と 0 は無効 |
| pixel_mask_file | マスクする論理 Pixel の JSON ファイル。省略時は無効 |
| unfolder | mosaix_split_timeframes=1。MosaixTimeframeSplitter:min_track_hits は 3〜有効層数、search_window_range は非負 |
| tracking | mosaix_seed_tracks=1、MosaixTracking:MosaixCKF:Chi2CutOff に正の chi2_cut_off |
| alignment | MosaixSplitting:eventAlignment=1、MosaixMille:versioned=1、acceptedTracksPerBatch と diagnostics。6 層追跡時の選別、fit_only、online、mode、fixed_layers に対応 |
| monitoring | MosaixMonitoring:trackEnabled=1、referenceLayer は有効層、snapshotEnabled は snapshots |
| output_directory | 共通の保存ルート。直下に Run ID ごとの新規ディレクトリを作成。既存 Run 内への入れ子は禁止 |

### Alignment の選別と Fit only

6 層で Tracking した結果から、外れ値がなく各層に重複測定のない Track を選ぶ。
Unfolder や CKF の条件はこの設定では変わらない。既定のバッチは採用 Track 1,000 本。
下の例は 100 本単位で試すための設定で、入力 JSON の `alignment` を置き換える。

```json
{
  "alignment": {
    "accepted_tracks_per_batch": 100,
    "diagnostics": false,
    "min_layers": 5,
    "require_endpoints": true,
    "fit_only": true
  }
}
```

| 選別 | min_layers | require_endpoints | 欠測を許す層 |
| --- | --- | --- | --- |
| A 全 6 層 | 6 または省略 | 省略 | なし |
| B 両端を含む 5 層以上 | 5 | true | L1〜L4 のうち 1 層まで |
| C 任意の 5 層以上 | 5 | false または省略 | L0〜L5 のうち 1 層まで |

B で必要な層数を満たしても L0 または L5 を欠く場合は `missingEndpoint` に記録する。
この Fit only の例は L0・L5 を固定し L1〜L4 の Y/Z を推定する。独立検証用には全 6 層の別データを使う。
同じ Run 番号を再処理するときは別の出力ルートか `--reprocess-of` を使う。

`fit_only` は省略時 false。true では Supervisor が出力検証の合格後に
`calibration.alignment.versioned_pede --mosaix --once` を実行し、完全バッチごとに
`jobs/v0-batch-N/result.json` を作る。既存の jobs は上書きしない。外部 Worker との併用は避ける。
Pede は位置補正量と統計誤差を計算する。Geometry は v0 に固定し、補正は適用しない。

- `state.json` の `alignment_fit.status` に running、no_complete_batches、fitted、
  fitted_with_warnings または failed を記録する。失敗時は error とバッチのログを確認する。
- completed と `verification.json` の passed は再構成出力の検証結果を表す。
  フィット失敗時は別に failed を記録し、フォアグラウンドの start は非ゼロで終了する。
  verify は Pede を再実行しない。
- Monitoring 起動時に `--alignment-run "$run"` で同じ Run を指定する。
  上段左はフィット済み Track の ACTS χ² の平均を Geometry ごとに、右は合計をバッチごとに表示する。
  下段の全再構成 Track の χ²/NDF とは対象と量が異なる。v0 のみなら、2 バッチ成功時も左は 1 点、右は 2 点になる。

### Hot Channel Mask

Run 設定のトップレベルに `"pixel_mask_file": "masks/hot.json"` を指定する。
相対パスの基準はリポジトリ直下。Web GUI ではサーバー起動時に
`--pixel-mask masks/hot.json` を指定し、Reconstruction の Pixel mask から選ぶ。
候補を複数登録する場合はオプションを繰り返す。

```json
[
  {"layer": 0, "tile": 1, "column": 52, "row": 230},
  {"layer": 3, "tile": 11, "column": 155, "row": 443}
]
```

各値は 0 始まりの論理アドレス。範囲は Geometry Layer 0–5、Tile 0–11、
Column 0–155、Row 0–443。DAQ Plane、GTA、設置方向による座標変換は適用しない。
空配列は無効。重複指定は一つにまとめ、同じ Pixel の全 Window の Hit を除外する。

Configure 時に原本を Run 内の `pixel_mask.json` に複製し、SHA-256 を
`manifest.json` の `sha256` に保存する。Start 時には保存したファイルを検証して使用する。
EICrecon 直接実行では `-PMosaixSplitting:MosaixHitReconstruction:pixel_mask_file=masks/hot.json` を指定する。

バースト判定にはマスク前の全 RawHit を使う。採用 TF でのみ Hit Reconstruction が
対象 Pixel を Clustering 前に取り除く。Clustering 無効時にも同じマスクが適用される。
Data quality の `pixel_mask_counts` は採用 TF の RawHit 数を全体と L0–L5 ごとに
Before、Masked、After で示す。After はクラスタ化前の残存 Hit 数。空 TF とバースト除外 TF は各欄に加算されない。

### Event Identification

Run Control の Reconstruction で Time cluster（既定）または Track candidate を選ぶ。
JSON の `unfolder` 内の設定は `MosaixTimeframeSplitter:` の同名パラメータに渡す。

```json
{
  "unfolder": {
    "event_identification": "time",
    "search_time_ns": 50000,
    "min_coincident_layers": 5,
    "recovery_min_layers": 4,
    "recovery_max_residual_z_mm": 1.0,
    "min_track_hits": 3,
    "search_window_range": 1
  }
}
```

各 RecHit の読み出し窓開始時刻を中心に前後 50 µs（端点を含む）を探索する。
前後 55 µs には `search_time_ns` を 55000 にする。5 層以上は時間一致のみで採用する。
4 層では両端の層を結ぶ X–Z 直線からの Z 残差が中間の各層で 1 mm 以内なら救済する。
時間領域内の全 Hit を 1 つの Child にまとめてから Seed を探索するため、
Track が 0 本または複数本の Child もある。3 層構成では既定の条件を満たさない。
従来の Track Candidate 単位で比較するには `event_identification` を `"track"` にする。
`search_window_range` は従来方式だけで使い、`min_track_hits` は両方式の Seed 探索に使う。

### TF ごとの Raw Hit 上限

Run 設定のトップレベルに `"max_raw_hits_per_tf": 1000` を指定する。Web GUI では
Reconstruction の Max raw hits / TF、EICrecon 直接実行では
`-PMosaixTimeframeSelection:max_raw_hits_per_tf=1000` を使う。
Tracking 対象外の層も含む全読み出し層の合計が 1000 なら採用し、1001 以上なら除外する。
除外 TF は Clustering の有無にかかわらず RecHit と Physics Event を生成しない。
親 TF の ID と Raw Hit は保持し、Hit Map と Correlation には含めない。

Data quality の `timeframes` で total、accepted、rejected を確認できる。
`raw_hits_per_tf_l0`〜`raw_hits_per_tf_l5` は各有効 Layer の空 TF と除外 TF も含む全 TF の分布（Log X / Log Y）。
Raw hits per TF では各層の分布を色別の折れ線で重ねて表示する。凡例には各層の 0 Hit の TF 数を示し、クリックで線の表示を切り替えられる。旧 ROOT の合計分布と quality 診断は互換性維持のため保存するが画面には表示しない。
Rejected TF の詳細は `eicrecon.log` の `MosaixRejectedTF` 行（JSON）に出力する。
例: `grep 'MosaixRejectedTF ' eicrecon.log`。
処理時刻と取得時の時間基準を区別し、観測された Window ID と時刻を Layer ごとに記録する。
選別結果は JANA 内部で共有し、
PODIO の出力スキーマは変わらない。
`verification.json` の `tf_audit.accepted` は受信側が受理した TF 数であり、選別で除外した TF も含む。
空 TF など、選別を通過しても Physics Event を生成しない TF があるため、
`zero_child_tfs` には採用 TF と除外 TF の両方が含まれ得る。

online を設定しない場合、静的 Geometry 検証と同様に Alignment Context を初期化するため、
telescope_zmq_source の alignment_volume に L4 の先頭センサーを指定し、
alignment_global_y_mm=0、alignment_first_sequence は uint64 最大値とする。
JSON 経由の桁落ちを避けるため境界値は十進文字列。運転中の補正切替や
自動適用は行わない。Active Layers を減らしても Geometry は全6層を保持する。
将来の方式追加時は manifest の schema と各設定グループを拡張する。
未定義キーや重複キーは黙って無視せず拒否する。

[5 層運転](MOSAIX_FIVE_LAYER.md) では Configure 時に L0/L4 固定、L1〜3 の Y/Z 補正用
alignment.json を Run 内に保存し、SHA-256 を照合する。旧版の 5 層 Run は読み戻し専用。
新規 PC で external/install に導入した場合、以下の例を含めて external/current を
external/install に読み替える。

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
既存 validation discovery に新規試験も含まれる。Stop 用の結合試験は末尾を参照。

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
| verifying | EICrecon が終了コード0で終了し、入力終了と親 TF の Drain を確認。別プロセスで ROOT 読み戻し中 |
| completed | TF 識別子、子イベント、PODIO、Monitoring、Alignment の検証に成功 |
| failed | 実行失敗、受信記録不一致、終了記録不足、出力検証失敗など |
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
残りとして保存し、完全バッチとは区別する。Fit only を指定した場合だけ、検証後に完全バッチをフィットする。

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
等しい。boundary.json にある Stream ID を全行で共有し、この制約を検査した上で Sequence
を一時 DB のキーとする。Stream ID のない下流の記録は同じ Run 内の親に結合する。
子はさらに eventID を使う。入力の総数だけで合否を決めない。各段階で重複を拒否し、
受理件数未満の全 Sequence を照合する。親ごとに必要な子の数を N とし、
各子の全段階に 0 から N−1 までの ID が一度ずつ現れることを確認する。
最後に監視 ROOT、Snapshot、Mille バッチと終了コードを含めて正常終了を判定する。

子が 0 件の TF も親の監視、Unfolder 記録、FinishEvent が必要。
Run 全体で Physics Event が 0 件なら固定版の標準 Writer は podio_metadata のみの
ROOT を生成する。0 TF では Snapshot の発行契機がないので latest.json を要求しない。
monitoring.root の検証は常に実施する。

verification.json の tf_audit に各段階の照合件数、子 0 件の TF 数、再 ACK 回数、
完了順が直前より小さくなった回数を記録する。ack_identity_verified と
receiver_ack_verified は Receiver 側の確認。Sender 側の受信は Run Control からは
観測できないため tf_audit.sender_ack_verified=false とする。結合試験では独立の Sender が
ACK 検証後に残した *.sender-acks を試験側で全件照合する。

### 適用範囲と試験

Receiver 内には全履歴を保持せず、監査ログはバッファ付きで出力する。
終了後の検証は一時 SQLite DB（ページキャッシュ目標 4 MiB）を使用する。
ディスク使用量は TF と子の数に比例する。正常 EOS と Operator Stop の両方で検証する。
プロセス強制終了や電源断後の永続 Queue・再実行保証は対象外。

```bash
ctest --test-dir build/step1 -R 'MosaixQueueBoundaryTest|MosaixZmqTransportTest' --output-on-failure
python3 -B -m unittest -v validation.test_mosaix_tf_audit
```

境界試験では実際の REQ/REP と同じ登録・応答処理を使い、登録拒否、登録例外、
ACK 送信例外、ACK 直後の監査例外を注入する。結合試験には実測の複数子 TF、
空 TF、ヒットありで子 0 件、DATA なしの外部 EOS を含む。

## Step 2b — Operator Stop

上記の inside 配列を使い、Start と同じ固定 Docker コンテナで実行する。
Receiver が running になれば TF 到着前でも停止できる。

```bash
"${inside[@]}" stop result/mosaix-runs "$id" --drain-timeout 120
"${inside[@]}" status result/mosaix-runs "$id"
```

Stop は要求を永続化して応答する。終了の成否は status で確認する。
同じ Run に対する再要求は最初の受付時刻・期限を保持して duplicate=true を返す。
先に外部 EOS で受付が閉じた場合は accepted=false、input_already_closed を返す。
Stop は上流や Pede に停止コマンドを送らない。

| 順序 | 記録と処理 |
| --- | --- |
| 1 | Stop は admission.lock を取得し、実行中の Receiver と監督プロセスの識別情報を検査して stop.json を原子的に公開する |
| 2 | Receiver は新規 DATA の登録を停止し、boundary.json に受理数、Stream ID、Queue 残数、外部 EOS 受信の有無と終了理由を保存する |
| 3 | FIFO 内の最後の DATA の後に内部の終了通知を置く。親発行完了時に input_end.json、全親の FinishEvent 後に drained.json を保存する |
| 4 | JANA は入力終了を受けて自然終了する。SIGINT、SIGTERM、強制終了や擬似 EOS は使用しない |
| 5 | 標準 Writer や各 Processor の Finish 後に監督プロセスが終了コードと理由を termination.json に保存する |
| 6 | verification.json に TF・子の突合、PODIO の読み戻し、Monitoring、Alignment、完了範囲を記録する |
| 7 | state.json を completed または failed に更新する |

### 競合時の規則

受理点は容量制限付き FIFO への DATA 登録成功時。Stop の受付点は stop.json の公開時。
同じ排他ロックの中で判定するため、受信・復号中の TF でも登録が後なら ACK しない。
登録が先なら ACK 送信前でも Drain に含める。ACK 送信例外は従来どおり異常終了とする。
Queue の空き待ち中には受付ロックを保持しない。満杯でも終了通知用の 1 枠を確保できる。
受信待ちでは既存の受信タイムアウト後、満杯待ちでは最大 20 ms 間隔で要求を確認する。
継続送信する Sender は未受理の要求でタイムアウトし得る。通信再試行・上流停止は上流の責任。

外部 EOS も同じロック下で境界を確定する。Stop 受付が先で、すでに受信処理中の実 EOS
もあった場合、終了理由は operator_stop、external_eos_received=true とし eos.json も残す。
外部 EOS が届かなければ eos.json は作成しない。TF 到着前の Stop は stream_id=null。
Operator Stop は受理済み範囲が完全でも external_stream_complete=false を維持する。
外部 EOS が先に境界を確定し、検証に成功した場合のみ外部 Stream 完了とする。

### Drain と出力

実行中の phase は stop_requested、draining、finalizing と進む。短い段階は
ポーリングの間に完了する場合がある。Drain 期限は Stop の要求記録作成時から
全親の FinishEvent と入力終了の両方が成立するまで。既定 120 秒、指定範囲は
0 秒超〜86400 秒。単調時計を使い、終了後の ROOT 読み戻し時間は含めない。
親の完了通知に加え、終了後の検証で必要な全子イベントが一致した場合にのみ
accepted_tf_complete=true とする。ACK は引き続き Receiver 側の記録に基づく。

期限超過時は phase=drain_timeout、drain_timed_out=true を保持して監督を継続する。
コンテナを維持して status、progress.json、eicrecon.log と各終了記録を確認する。
自動 kill・再起動・Run の再利用は行わない。遅れて終了した場合も出力を検証するが、
終了コード 0 でも最終状態は failed。プロセスが戻らない場合は監督を続ける。

実行中の Tracking、Alignment 選別、Mille 書き込みは中断しない。完成バッチと残件を
既存の versioned Mille が確定し、未完成分は incomplete、pede_eligible=false のまま
保存する。Mille の v0.stats.json の eos は既存 Processor の Finish を示す。
通信上の EOS の根拠は Receiver の eos.json。Fit only の実行は終了境界の確定と出力検証の後。
実測 Run で online を選んだ場合は mailbox を開き、Stop 以後は新しい補正を受け付けない。

### Stop 結合試験

固定 Docker 内で BUILD_TESTING=ON のビルドを使用する。テスト専用プラグインは
通常のビルド対象外。実 Receiver の Queue 登録直後、Queue 取り出し前、実 EOS 受信直後、
子 Physics Event 処理中に待機させて再現性を確保する。通常プラグインにはこの待機処理を
コンパイルしない。試験側で独立して MosaixMxtfSender を起動し、送信側 ACK ログも照合する。

```bash
cmake --build build/step1 -j2
cmake --build build/step1 --target MosaixStopTestSource -j2
python3 -B -m validation.check_mosaix_stop result/step2b-new \
  --simulation result/e2e/small/built/frames.jsonl --measured result/step1a/frames.jsonl
```

実測は EOS 行なしの JSONL を使用する。意図的に EOS を送らない試験では、外部 Sender の
入力 EOF または通信タイムアウトによる非ゼロ終了を検証する。これは EICrecon の終了コードと別に扱う。

## Step 2c — 終了済み Run の Verify

固定 EIC Docker 内で、終了時と同じ検証処理を新しいプロセスで実行する。
冒頭で定義した rc と、終了済み Run の id を用いる。

```bash
"${rc[@]}" verify result/mosaix-runs "$id"
```

Python では `calibration.mosaix_run_control.verify(output_directory, run_id)` が
JSON と同じ辞書を返す。Run Directory を共有ロックし、completed と failed のみを受け付ける。
Supervisor がロック中の場合や incomplete、verifying を含む未確定状態では実行を拒否する。
元の state.json、termination.json、verification.json、設定、監査ログ、成果物は読み取り専用。
再検証ごとに出力先直下の `rechecks/<Run ID>-<UUID>.json` に保存する。
このため出力先の履歴領域には書き込み権限が必要。Run Directory の複製を検証する場合も
Run ID を保持する。manifest の絶対パスは設定照合に使い、ファイルは指定した Run 内から読む。

| 結果 | 意味 |
| --- | --- |
| original_state / original_reason | 保存された最終状態と理由。再検証による変更なし |
| exit_code / process_succeeded | EICrecon の終了コードと 0 終了の確認 |
| termination_reason / external_eos_received | 受付終了の理由と実 EOS の観測。Stop と EOS の競合時には両方を記録 |
| drain_timed_out | Drain の期限超過。Step 2a の外部 EOS はこの機構がなく null |
| accepted_tf_complete / ack_identity_verified | 受理した全 TF と子の処理記録、Receiver の ACK 記録を識別子単位で照合 |
| sender_ack_verified | Sender の受信は観測できず null。既存 tf_audit 内の false は未確認を示す |
| external_stream_complete | 外部 EOS が終了理由で、受付境界と処理監査が一致した場合のみ true |
| podio_verified / monitoring_verified / alignment_verified | 各保存先の読み戻し。errors に検出箇所を記録 |
| files_verified / data_verified | 出力間の照合まで完了し、監査も含めた検証に成功したか |
| passed | 元の Run の成功と再検証成功をともに要求。Drain タイムアウト後の data_verified=true でも false |

CLI は passed=true で 0、検証不合格で 1、引数不正・実行拒否・履歴保存不可で 2 を返す。
前提の記録が欠ける場合は error を確認する。未到達の検査は成功と判定しない。
Step 2a は eos.json を境界に使う。識別子監査導入前の Run は完全性を証明できない。

### 照合内容と限界

* manifest と凍結ファイルの SHA-256、設定から再生成した JANA パラメータと Geometry XML、
  Run Number、ready、受付終了、Drain、終了理由の整合を確認する。固定 Geometry は v0。online では各版の適用境界、判定記録、復元履歴も照合する。
* SQLite の一時索引に子と Tracking ログの位置を記録し、Worker の出力順に依存せず照合する。
  TF 内の子 ID と Run 内の physicsEventNumber の両方で欠損と重複を検出する。
  標準 PODIO の EventHeader、メタデータ、Hit、Seed、Trajectory、Resolved Track の値と参照を突合する。
* Monitoring の TF・Event・Track 数、最終 Snapshot の Run、層、Version、各ヒストグラムの
  エントリ数とビンを照合する。TF がない場合と Snapshot 無効時は最終 Snapshot を要求しない。
* 選択された Alignment Track から journal、Batch 内のレコード番号と受領記録をたどり、
  完成・未完成それぞれのバイナリの SHA-256、デコード件数、適格性、Geometry と Fit の識別情報を検証する。
  Pede の再計算や物理精度の判定は行わない。記録一式の同時改ざんを証明する外部署名機構はない。

### 再現試験と今後の統合時の確認

空の出力先で Step 1c と Step 2b の結合試験を全ケース実施した後、次を実行する。
破損試験は一時領域の複製だけを変更し、各 Verify 前後で Run 内のファイルの SHA-256 と更新時刻を比較する。

```bash
bash environment/run.sh python3 -B -m unittest -v validation.test_mosaix_verify
bash environment/run.sh python3 -B -m validation.check_mosaix_verify result/step2c/external result/step2c/stop
```

将来の Rotation、Coarse Alignment 統合時は Version 遷移前後の親子割当、回転・並進を含む
Geometry と Batch、ラベル、未完成 Batch の分離、旧 v0 Run の再検証を試験する。
Monitoring 改善時は旧・新 Snapshot の項目とビンの対応、Unfolder 改善時は子 0 件・複数件、
順序逆転、Event ID の連続性、Worker 数による差の有無を再確認する。

## Web GUI

### 常駐 Docker と起動手順

リポジトリ直下で実行する。Step 1c と同じビルドと実行環境が必要。
同じ Docker 内で Web Server と CLI を動かす。Web Server を PID 1 にせず、
Supervisor の存続を確保する。ホストのブラウザには localhost の同一ポートだけを公開する。

```bash
image=eicweb/eic_xl@sha256:67c914295a92396040c3051360d70786df9c1ee8458264ad0b83cd1a8ccf3d05
common=$(git rev-parse --path-format=absolute --git-common-dir)
mkdir -p result/.environment
cid=$(docker run -d --rm --init --platform linux/amd64 \
  -p 127.0.0.1:8091:8091 -e TESTBENCH_IMAGE="$image" \
  -e MILLEPEDE_PREFIX=/work/external/current \
  --mount "type=bind,source=$common,target=$common,readonly" \
  -v "$PWD:/work" -w /work/result/.environment "$image" sleep infinity)
echo "$cid"
docker exec -it "$cid" bash -lc 'cd /work && exec python3 -Bu -m calibration.mosaix_run_api --docker-published --port 8091 --output result/mosaix-runs'
```

[Run Control を開く](http://127.0.0.1:8091/)。Web Server のみを再起動する場合は、
Web Server の端末で Ctrl+C を押し、同じ cid で最後の docker exec を再実行する。
ブラウザ終了・再読み込み・サーバー再起動では Stop を要求しない。
Docker 自体の終了は実行中の全プロセスを停止する。全 Run の終了と検証を確認するまでコンテナを維持する。
CLI との併用は上記の inside 配列で同じ cid を指定する。別のコンテナからは Receiver の実行を確認できず Stop が無効になる。

* 既定の bind は 127.0.0.1。--docker-published はコンテナ内で全インターフェースに bind するため、
  上記の localhost ポート転送と信頼できる Docker ネットワークでのみ使う。ユーザー認証・TLS は提供しない。
  ローカル利用者と同じ権限を持つクライアントを信頼する構成。外部公開しない。
* --output と --geometry は繰り返し指定できる。GUI から選べる出力先と Geometry JSON の許可リストになる。
  既定は result/mosaix-runs と geometry/mosaix/development.json。
  既存の CLI Run は配置された出力先を --output に含める。再処理は既存 CLI の --reprocess-of を使用する。
* --dashboard は既存 Dashboard の URL。既定は http://127.0.0.1:8080/ 。
  [Monitoring の手順](MOSAIX_HIT_MONITORING.md) で対象 Run の snapshots を指定し、リンク先で Run ID を照合する。
  Web GUI は Dashboard の対象 Run を切り替えない。
* Receiver Endpoint はコンテナから見たアドレス。例の 127.0.0.1 は同一コンテナの Sender 用。
  Web ポートで MXTF は受信しない。上流の起動、送信、停止は別途行う。

### シフターの操作

1. New Run で Run Number、Geometry と Pose、Endpoint、Active Layers、Workers、
   Clustering、Unfolder、Tracking、Alignment、Monitoring、Output Directory を選ぶ。
   6 層 Geometry で 5 層を読むときは非読出し層だけを外し、Reference Layer と最小ヒット数を確認する。
   Active Layers は入力の期待マスクであり、Sender の設定は変更しない。
2. Configure で設定を確定する。履歴から同じ Run を選択できる。
   Start 後は starting から running になり Receiver 準備完了と表示されるまで送信を待つ。
3. Stop では対象 Run ID を確認する。受付応答は非同期。stopping → draining → verifying の間は
   終了処理中で、短い状態はポーリング間隔内に通過する場合がある。外部 EOS の場合は Stop 操作不要。
   Drain 期限超過時は強制終了せず Step 2b の異常時手順に従う。
4. completed / failed と終了理由、自動検証、出力先を確認する。Verify は確定済み Run の再検証。
   Verify history を展開して個別判定と保存先を確認する。incomplete の場合はログとプロセスを確認する。

### CLI との対応

| HTTP | 処理 |
|---|---|
| GET /api/options | 出力先・Geometry 候補、既定値、Dashboard URL |
| GET /api/{index}/runs | 出力先の履歴と status() |
| GET /api/{index}/runs/{id} | status()、監査進捗、終了時検証と再検証履歴 |
| POST /api/{index}/configure | JSON を一時ファイル経由で configure() に渡す |
| POST /api/{index}/runs/{id}/start | 固定引数の既存 CLI から start(detach=True) を実行 |
| POST /api/{index}/runs/{id}/stop | confirm に同一 Run ID を要求し stop() を呼ぶ |
| POST /api/{index}/runs/{id}/verify | verify() の結果を返す |

index は --output の指定順に 0 起点。POST は application/json と X-Mosaix ヘッダー値 1 を要求する。
Web 側に独立した Run 状態は保存しない。表示上の stopping は stop.json または stop_requested、
draining は boundary.json または draining / finalizing / drain_timeout に対応する。
運転中は transport.log の書き込み済み行を差分集計する。Queue は queued と emitted の差で、
処理中の親 TF は含まない。バッファ反映前の未取得値は「—」を表示する。低レート・短い Run では
終了まで未取得のことがある。受付境界、入力終了、Drain の記録と終了時監査で最終件数を確認する。
運転中のカウンターは識別子監査の合格を意味しない。

### 試験

```bash
bash environment/run.sh python3 -B -m unittest -v validation.test_mosaix_web
# 上記 Docker で Web Server のみ停止し、同じ公開ポートを試験側に渡す
node validation/check_mosaix_web.cjs "$cid" 8091 result/web-check-new result/step2c/stop
```

Chrome 結合試験はホストの Google Chrome、Node.js、Playwright、Docker CLI を使う。
新規出力先と Step 2b Stop 結合試験の出力先（Run 305 を含む）を指定する。
専用コンテナで実施し、Simulation と実測の入力は Step 1c と同じ場所に置く。
外部 Sender は試験ドライバーが起動する。5 層の試験は 6 層 Simulation の L5 を除き、mask=31 を送る。

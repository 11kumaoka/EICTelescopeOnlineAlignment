# MOSAIX Run Control — Step 1b

対象は MXTF ACK v3 入力の EICrecon の Configure と状態参照。既存 SVT の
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
| endpoint | mosaix-mxtf-ack: に続く TCP bind アドレス。IPv4 または * と 1〜65535。ポートの空きや接続性は未確認 |
| active_layers | MXTF activeLayerMask の期待値をビット和で保存。0〜5 の異なる 3〜6 層。受信側に上書き用の JANA 設定はない。照合は後続 Step |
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
検証可能な configured Run ID が必要。元 ID を reprocess_of に記録する。
Run ID は run-番号-UUIDv4（ハイフンなし）。同一ルート内は排他的 mkdir で衝突時も
上書きを防止する。独立したルート間の一意性は UUID に依存する。

- manifest.json は確定設定、解決済み JANA 設定、入力 resource、期待マスク、成果物の相対パス、入力 SHA-256 を保持する。
- geometry.json と geometry.xml は入力と解決結果。environment.json は Configure 時点の Git HEAD、制御コードと provider の SHA-256、Docker イメージ、Python、OS、EICrecon パス、Mille prefix を記録する。実行時の確認は後続 Step。
- state.json は Run ID、番号、UTC 日時、状態、manifest の SHA-256 を保持する。確定済み Run の編集 API は設けない。
- eicrecon.log、ready/progress/eos.json、children.jsonl、tracks.jsonl、標準10コレクションの reconstructed.root、monitoring.root、snapshots/、mille/、termination.json、verification.json は保存先のみ予約する。プラグインが新規作成する出力は事前に作成しない。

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
既存 validation discovery に新規試験も含まれる。Start、Stop、Graceful Shutdown、
ACK 済み TF の Drain は実装対象外。

# MOSAIX の Run を切り替える

リポジトリのルートで `bash run.sh` を使います。通常は装置の設定を一度作り、取得ごとに `--run` だけを変えます。過去の Run の出力、補正結果、比較用イベントは不要です。

保存した入力で再 Tracking やフィットの比較を行う場合は、取得時に `--debug` を指定し、完了後に [Offline Alignment](../studies/offline_alignment/README.md) を使います。通常の取得では、確認済み区間の MXTF が順次解放されます。

## 最初に確認すること

ホストの Python 3.10 以降と NumPy を使います。必要に応じて `MOSAIX_PYTHON` に Python のパスを指定してください。実行時には [初回準備](MOSAIX_TESTBEAM.md#初回準備) の Docker、Millepede、tracking provider、JSROOT が必要です。

```bash
bash run.sh --config configs/run93.json --check
bash run.sh --config configs/run93.json
```

`--check` では入力ヘッダーと層の対応を読み、Geometry XML と再構成設定を一時的に作って検証します。ファイル全体の再生、コンパイル、フィットは行いません。出力された L 番号、P 番号、ファイル名を配線表と照合してから実行してください。

| 設定 | 用途 |
|---|---|
| [configs/mosaix.json](../configs/mosaix.json) | 新しい6層構成のひな形。Run 番号は起動時に指定します。Geometry は開発用の例です。 |
| [configs/kek_december.json](../configs/kek_december.json) | 12月のKEKで使った6層構成。ビーム順は P01・00・02・06・03・04。ファイル名が 05 の入力は P06 です。Chip 名も照合します。 |
| [configs/run93.json](../configs/run93.json) | 上記の装置設定に Run 番号、マスク3ピクセル、表示イベント14件を加えます。Run 93 の再現に使用します。 |
| [configs/run70.json](../configs/run70.json) | 実測5層の入力例。L0〜4 の取得、Tracking、Monitoring、ROOT 出力を行う構成です。 |

イベント識別は時間クラスタリングを使います。 `unfolder.recovery_min_layers` が Tracking 対象の層数を超えると、起動前にエラーになります。例えば6層設置でTracking対象が4層なら、通常5層・救済4層の設定を使用できます。通常の再構成と各 Set の再 Tracking では、イベント識別、クラスタリング、Seed、CKF、採用条件の設定を共通の処理で生成します。再 Tracking は Set ごとの Geometry と出力先を使用します。

## Monitoring の負荷と更新間隔

通常は画面上部の `Per tab` のままで使えます。表示中のタブに必要なデータだけを読み、バックグラウンドに回ったページでは自動更新を止めます。タブの切り替え時には同じ Snapshot を利用します。手動の Refresh は従来どおり対象タブだけを更新します。Pause 中でも、未表示のタブを開くと独立した集計データを初回だけ取得することがあります。

| 項目 | 設定名 | 既定の間隔 |
|---|---|---|
| Run の終了状態 | `status` | 1 秒 |
| Hit maps / Correlations / Event display | `hits` / `correlations` / `events` | 3 秒 |
| Data quality / Tracks / Alignment | `quality` / `tracks` / `alignment` | 5 秒 |
| Statistics | `statistics` | 2 秒 |

画面上部で秒数を選ぶと全タブ共通の間隔に切り替わります。タブ別の既定値は設定 JSON の最上位に `"refresh_seconds": {"hits": 3, "tracks": 5}` のように指定します。各値は 1〜3600 の整数です。起動時には次のように個別に上書きできます。

```bash
bash run.sh --config configs/run93.json --refresh hits=3 --refresh tracks=5 --snapshot-interval-seconds 2
```

監視用データの書き出しは別周期です。`snapshot_interval_seconds` の既定値は 2 秒です。長くすると表示用ピクセルマスクの反映も遅くなります。計測する場合は設定 JSON の最上位で `"snapshot_timing": true` を指定します。ログの `MosaixSnapshotTiming` にロック待ち、保持、ファイル公開の所要時間がそれぞれ `lock_wait_ms`、`lock_held_ms`、`publish_ms` で出ます。

通常の起動では、初回と以降10回の更新ごとに全マップを含む ROOT を保存します。初回の後は更新間隔が2秒なら約20秒ごとです。間の更新では変化したビンの値と統計量を記録し、画面に必要なマップの差分を配信します。統計や Tracks の更新周期は変わりません。マスク変更、マップ構成変更、差分が大きい場合、正常終了時にも完全な ROOT を作ります。JSON の `full_snapshot_every` または `--full-snapshot-every` で1〜32を指定でき、1なら毎回全マップを保存します。Hit maps と Correlations の一覧は Canvas で描き、拡大・詳細操作には各図の Expand を使えます。

Track Set を使う通常実行では Acquisition と Final の CKF 試行履歴をイベントごとに圧縮し、`tracks.jsonl` に位置とステータス集計、`tracks.jsonl.attempts.zlib` に詳細を記録します。64 MiB を超える例外的な記録は JSONL 内に保持します。正常終了後の保存先は `acquisition/` と各 `set_alignment/set-*/` です。中間反復では CKF の試行詳細の作成を省きます。`--debug` は中間反復を含めて従来の JSONL 内に詳細を記録します。

- **Event display** では Acquisition と Final の各直近 10 件に詳細を含めます。それより古いイベントも従来の一覧から選べます。別の閲覧者が更新を続けて古い一覧の有効期限が切れた場合は、Resume で一覧を更新してください。保存版 HTML には一覧内の全件の詳細を収録します。
- **Tracks** の長い TF 時系列は画面幅ごとの最小・最大を時刻順に表示します。拡大ボタンを押すと全点を確認できます。表示の集約は ROOT、Tracking、Alignment の入力には影響しません。
- **Reset maps** の基準はブラウザ内で圧縮された ROOT と必要な差分のまま保持します。別の Layer や Window へ切り替えても同じ基準との差分を表示します。

## 別の Run を再生する

Run 93 と同じ配線・Chip・層位置・向きで取得した別の Run なら、装置設定を再利用できます。以下の 105 は例です。入力先は `result/run000105/first100000/` です。

```bash
bash run.sh --config configs/kek_december.json --run 105 --check
```

`kek_december.json` 単体では、どの Run 番号でもマスクと表示イベントは空です。Geometry のファイル名にある `run93_nominal` は初期配置を表し、補正結果を含みません。配線や層位置が違う場合は別の装置設定と Geometry を用意してください。

Run 固有の値も保存する場合は、装置設定と同じディレクトリに次のような JSON を置き、`--config` に指定します。マスクも表示イベントも省略できます。

```json
{
  "setup": "kek_december.json",
  "run": 105,
  "mask": "run105_mask.json",
  "monitoring": {"example_events": [[20, 0]]}
}
```

`setup` を指定するファイルでは上の4項目が使えます。装置設定は1段だけ参照でき、`setup`、`run`、`mask`、`monitoring` を含めません。入力と Geometry は装置設定の場所、マスクは Run 設定の場所を基準に解決します。従来どおり1ファイルにもまとめられます。

**Run 番号を変更する場合**　設定内の `run` と異なる番号を `--run` で指定すると、マスクと表示イベントの両方を解除します。マスクを明示的に再利用する場合は `--mask` を指定してください。`--check` の `Masked pixels` と `example events` で適用件数を確認できます。

新しい装置設定を作る場合は、以下の例を使えます。6層のファイル名が `00_run000123.mxcr` などの場合です。

```bash
cp configs/mosaix.json configs/beam.json
bash run.sh --config configs/beam.json --run 123 --check
bash run.sh --config configs/beam.json --run 123 --tracks 200
```

JSON の相対パスは設定ファイルのディレクトリが基準です。コマンドラインの相対パスはリポジトリのルートが基準です。オプションは JSON より優先します。下記は外部ディスクにある別の並びを指定する例です。

```bash
bash run.sh --config configs/beam.json --run 123 \
  --input '/data/{plane:02d}/run{run:06d}.mxcr' --check
```

| 変更したい内容 | 指定場所 |
|---|---|
| 取得番号、入力ファイル | `run`、`inputs.files` または `--run`、`--input`。パターンに `{run}`、`{plane}`、`{layer}` を使用できます。 |
| 層と配線 | `active_layers` は読み出す論理層番号の昇順。配線が異なる場合は Geometry の `daq_planes` をビーム順に設定します。ファイル名が規則的でない場合は Run 93 のように `inputs.files` を DAQ 番号ごとの辞書にします。 |
| 位置・向き、マスク | `geometry`、`mask` または `--geometry`、`--mask`。マスク省略時は空です。Geometry の `layer_x_mm`、`tile_poses`、反転、初期補正を確認してください。初期補正 `updates` は 0 件または 1 件です。 |
| 取得条件 | `integration_window_ps` は既定で 50000000 ps（50 µs）。全入力のヘッダーと一致させます。`max_raw_hits_per_tf` は 0 で上限なし。`clustering` は真偽値です。 |
| イベント識別・Seed | `unfolder` 内の `search_time_ns`、`max_initial_slope`、`max_residual`（mm）、`preferred_seed_residual_mm`。 |
| Tracking | `tracking` 内の `chi2_cut_off` は CKF の判定値です。`beam_q_over_p` は符号付き電荷と運動量の比（GeV⁻¹）。`recovery` は文字列の `"0"`（無効）または `"1"`（有効）です。 |
| Track Set | `sets.tracks` または `--tracks` は Alignment に採用した本数の目安です。既定は 100 本、時間上限なし。親 TF を分割しないので実際の本数は超える場合があります。 |
| 反復・並列数 | `sets.iterations`、`sets.jobs`、`workers` または `--iterations`、`--jobs`、`--workers`。順に Set 内の反復上限、同時処理する Set 数、取得側のワーカー数です。 |
| 採用条件 | `sets.min_layers`、`sets.require_endpoints`、`sets.max_outliers`。収束条件は `sets.policy` に [既存の判定項目](../calibration/alignment/set_fit.py) を指定します。 |

## 層数と採用条件を変更する

`run.sh` の MXTF 経路では、Geometry の `layer_x_mm` の要素数が物理層数です。4〜7層、各層12タイル、ビーム方向は Global +X です。以下の例は等間隔の仮想配置です。実機では層位置、向き、配線、マスクを測定条件に合わせてください。

| 設定例 | 物理層数 | Alignment の最低測定点数 | 中間層の Outlier 上限 |
|---|---:|---:|---:|
| [layers4.json](../configs/examples/layers4.json) | 4 | 4 | 0 |
| [layers5.json](../configs/examples/layers5.json) | 5 | 4 | 1 |
| [layers6.json](../configs/examples/layers6.json) | 6 | 5 | 1 |
| [layers7.json](../configs/examples/layers7.json) | 7 | 6 | 1 |

例の Run 番号は 105 です。ファイルなしで設定、配線、Geometry の生成と Track Set の初期化を確認できます。以下のコマンドは受信を開始しません。

```bash
for n in 4 5 6 7; do
  bash run.sh --config "configs/examples/layers${n}.json" --run 105 --live --check || break
done
```

- **物理層と配線**　`layer_x_mm` をビーム順に並べ、必要なら同じ長さの `daq_planes` に実際のDAQ番号を指定します。DAQ番号が06でも、論理層はこの配列内の位置で決まります。
- **読み出し**　`active_layers` は実際にデータを受け取る論理層です。省略時は全物理層を使います。例えば6層設置して最後が読めない場合、Geometry は6層を保ち `"active_layers": [0, 1, 2, 3, 4]` を指定します。
- **Tracking**　`tracking.layers` は読み出し層から選ぶ4層以上のリストです。省略時は読み出し層をすべて使います。Seed の最低層数は `tracking.min_seed_layers`（既定3）、CKF の最低測定点数は `tracking.min_track_layers`（既定4）です。
- **Recovery**　4〜7層で `tracking.recovery` に文字列を指定します。`"0"` は通常探索、`"1"` は追加 Seed、逆向き CKF とタイル境界での再試行も使います。時間クラスタリングの `unfolder.recovery_min_layers` は別の条件です。
- **反復Alignment**　上の例のように `sets` にオブジェクトを指定すると有効になります。従来の4・5層設定で Recovery と Track Set の指定がなければ、どちらも無効です。`"sets": false` または `--no-sets` で反復を止められます。Run 70 の既存設定は取得と再構成のみです。
- **Track選別**　Tracking対象を N 層とすると、`sets.min_layers` は 4〜N、既定は max(4, N−1) です。部分Trackを許す場合は `require_endpoints` が既定で有効になり、Tracking対象の最上流と最下流の測定が必要です。`max_outliers` は0または1です。1にするには両端必須かつ最低測定点数が N 未満である必要があります。除外点は測定点数に加えません。
- **基準層と補正**　`sets.fixed_layers` は既定の `[]` で全Tracking層を可動とし、座標系の拘束を使います。2層を昇順に指定するとその層を固定します。両端必須の場合は両端の2層を指定します。Tracking対象外の層は動かしません。反復 Alignment は X・Y・Z・Rx の段階から始め、品質を満たす場合に Ry・Rz を試します。情報が足りない場合、層数の変更だけでは収束しません。

### 既存設定の移行

標準の `run.sh` は Track Set ごとの反復 Alignment に統一しました。同梱の設定は移行済みです。独自の装置設定を使う場合は、以下を変更して `--check` を実行してください。

| 旧設定 | 変更内容 |
|---|---|
| `unfolder.min_track_hits` | 同じ値を `tracking.min_seed_layers` に移動 |
| `unfolder.search_window_range` | 削除。時間クラスタリングの探索幅は `unfolder.search_time_ns` で指定（既定は1積分窓） |
| `unfolder.event_identification`、`sets.mode` | 項目を削除。時間クラスタリングと段階的な6自由度補正を使用 |
| `tracking.recovery` の `"seeds"`、`"backward"` | 両方を有効にする場合は `"1"`、通常探索のみなら `"0"` |
| `sets.seconds`、`--set-seconds` | 削除。採用本数を `sets.tracks` で指定 |
| `--wire-segment-tfs` | 必要な場合のみ装置設定の `wire_segment_tfs` に正の整数を指定。0 は使用不可 |

過去の6層の逐次 Geometry 更新や Run 終了後の Fit only は、比較検証のため低レベルの Run Control に残しています。標準の起動コマンドや Web 設定画面からは選択しません。


### Event display に残すイベント

設定 JSON の最上位に次の項目を追加できます。各組は取得時の TF 番号と、その TF 内のイベント番号です。どちらも 0 から数えます。

```json
{
  "monitoring": {
    "example_events": [[6371, 0], [42348, 1]]
  }
}
```

Acquisition と Final でそれぞれ該当するイベントを直近200件の範囲外でも一覧に残し、★で示します。Final でも Set 内で振り直した TF 番号は使用しません。再構成でイベント番号が変わると、同じ番号が同じ Hit の集合を表すとは限りません。指定は表示用で、Track の選別には影響しません。

Run 93 の14件は `configs/run93.json` で指定しています。省略時や空配列では固定しません。設定内の `run` を `--run` で別の番号に変更した場合も固定を解除します。過去の Run の設定はそのまま保たれ、指定がない旧 manifest から再表示する際に Run 番号による自動選択は行いません。

## 同期とライブ入力

Periodic Trigger 方式では、MXCR ヘッダーの対象外タイルからの DATA を `unconfigured_tile` として監査ログと該当する層の品質情報に記録します。この理由だけで Hit や TF を削除することはありません。

既定の `sync_mode` は `periodic-trigger` です。Window ID が逆転した区間は全有効層で除外します。変更する場合は `skip_reversed_stf` を指定します。ヒットで同期する場合は `sync_mode` を `hit-correlation` とし、`reference_layer` と `tf_width_us` を指定できます。TF 幅の既定は 600 µs で、積分窓の整数倍にします。

```bash
bash run.sh --config configs/beam.json --run 123 --live --check
bash run.sh --config configs/beam.json --run 123 --live
```

`--live` はファイル再生を省き、ローカル PC の 127.0.0.1 だけに受信ポートを公開します。`inputs.first_port` の既定は 5600、各ポートは先頭番号＋論理層番号です。`inputs.endpoint` で変更できます。5556 はコンテナ内の MXTF 用です。送信先には事前チェックで表示したアドレスを使います。受信準備完了後に各層から ZeroMQ PUSH でヘッダーを含む MXCR を送信し、最後に各層で長さ 0 のメッセージを送ります。`inputs.chips` がある場合は受信したヘッダーと照合します。ヒット同期では実際の読み出しに合わせて `inputs.active_gta` と `inputs.zero_suppression` も確認してください。

## NestDAQ などの外部 MXTF から直接取得する

既存の `--live` は各層の MXCR 入力用です。上流で既に TF を構築した場合は `--direct-mxtf` を選びます。下の例は既存の KEK 6 層設定と例示の Run 番号 123 を使います。最初のコマンドは設定確認だけを行い、次のコマンドで受信を開始します。

```bash
bash run.sh --config configs/kek_december.json --run 123 --direct-mxtf --check
bash run.sh --config configs/kek_december.json --run 123 --direct-mxtf
```

- ホストにはループバックの `tcp://127.0.0.1:5556` のみを公開します。コンテナ内は `tcp://0.0.0.0:5556` で bind します。別ホストへの公開は行いません。
- `Ready for external MXTF` の表示後、送信側は [MosaixZmqSender](../streaming/zeromq/src/MosaixZmqTransport.cc) と同じ ETZ1 v3、ZeroMQ REQ/REP、[MXTF FlatBuffers](../streaming/serialization/schema/MosaixTimeframe.fbs) を使います。単一 Stream、0 始まりの連続 Sequence と同一の TF ID、Geometry に合う論理層・active mask、TF 内相対 Window が必要です。Hit のない TF も送信し、各 DATA と最後の EOS で ACK を待ちます。任意の PUSH 送信を受けるモードではありません。
- 上流に JSONL 保存・Set 管理・再送用データの長期保持は不要です。ACK タイムアウト時の通信再試行には直前の同一メッセージを使います。EICrecon が受信した TF のうち、受け入れるものをディスクへ書き出してからキュー登録・ACK を行います。ACK は Tracking 完了や停電時の永続性を保証しません。
- MXTF に TF の開始 Window と実効長は含まれません。直接入力では取得開始・終了 Window は null です。Builder 固有のトリガー履歴や取得時刻を使う図は表示対象外です。MXCR 入力では従来の時刻記録を使用します。

## Alignment backlog と MXTF の解放

Track Set 有効時の保存元は取得用 EICrecon です。両入力方式とも、Run ディレクトリ内の `received/wire/` に既定で 1,024 TF ごとのファイルを作ります。内容はデコード済みの TF ID、Hit 列と必要に応じて active mask です。元の MXCR や転送ヘッダーは含みません。Python Coordinator が Set の範囲だけを切り出し、反復用のローカル Sender と別の EICrecon に渡します。`--no-sets` または `"sets": false` では、どの入力でも再処理用 MXTF を保存しません。MXCR 入力時の Builder は取得時刻と品質確認用のログを残します。過去の Run の検証では `builder/wire.jsonl` を読み取り専用で参照できます。

Alignment タブの **Alignment backlog** は `set_alignment/backlog.json` を読みます。Coordinator は約 1 秒ごとに集計し、直近 180 点と最大値を記録します。ブラウザーの更新周期はタブ設定に従います。

| 表示 | 意味 |
|---|---|
| Queued sets | 区間確定後、Worker を待つ Set 数。Oldest wait は待機開始からの実時間 |
| Active sets | 実行中の Set 数と上限。Completed は最終出力ができた Set 数で、STABLE 数とは異なります |
| Pending TF | 取得側の親・子を照合した TF 数から最終出力済み TF 数を引いた値。収集中・待機中・処理中を含みます |
| MXTF on disk | 再処理用 MXTF 本体の残存量。ROOT、監視用ログ、作業領域は別です。Disk free は実行領域の空き容量です |

最終 PODIO の検証と公開を終え、出力 ROOT のハッシュと補正記録を照合した後、先頭から連続して確定した範囲に完全に含まれる書き込み済みファイルだけを解放します。後続 Set が先に完了しても、未完了 Set と共有するファイルや書き込み中のファイルは残ります。EOS 後も残りの Set を処理し、端数は INCOMPLETE として最終再構成します。

分割幅は装置設定の最上位 `wire_segment_tfs` で変更できます。`--debug` でも同じ分割形式を使い、順次解放を止めて正常終了後も分割ファイルと中間結果を残します。通常運転で既に解放した TF の再解析には上流の原データが必要です。分割幅はディスク容量の上限ではありません。採用 Track が少なく Set が閉じない間も保存は続きます。未処理区間が増え続けるとディスクを使い切る可能性があり、自動上書きや Alignment の遅れに応じた送信制限はありません。

## 出力と確認

実行ごとに `result/runNNNNNN/capture-…/` を新規作成します。入力は読み取り専用です。`--no-monitor` でブラウザを開かずに完走できます。

- `monitor.html` で取得と最終結果、`alignment.html` で各 Set の反復を確認できます。後者は反復 Alignment が有効な場合に作成します。
- 取得側の Geometry は v0 に固定します。各 Set は開始時点で利用できる直前の STABLE を初期値とし、その Set の TF だけで再 Tracking とフィットを繰り返します。χ² を新しい収束条件には使いません。
- `set_alignment/set-*/` に各 Set の最終 ROOT と `calibration.json` を保存します。各 Set の収束状態は個別に記録されます。Tracks の residual は検証済み STABLE の最終再構成から集計します。
- `INCOMPLETE` を含む全 Set で最終再構成の Track 数などを検証します。EIC 環境では ROOT ファイルの `MosaixTrackSet` とも照合します。
- 監視データの保存内容、Run ID、TF 数、保存した HTML のハッシュを確認してから、残りの取得用一時データを削除します。MXTF 本体は上記の手順で順次解放します。`--debug` で中間結果も残せます。反復しない場合の ROOT は `runs/run-*/reconstructed.root` です。
- `inputs.json`、`run.json`、`workflow.json`、`geometry.json`、`pixel_mask.json` で実行条件を確認できます。問題があった場合は同じフォルダ内の各プロセスのログを確認してください。

過去の Run 93 との厳密な比較や専用の回帰試験には従来の `bash validation/start_run93_recovery.sh` を使えます。

## 最後の TF の後

通常終了時は、取得側の検証後も未処理・処理中の Set のフィット、最終再構成、検証まで待ちます。Run 93 設定は採用100本に達した TF の末尾で区切り、各 Set 最大12反復です。全 Set が STABLE に達する保証はありません。

| Set の状態 | 最終再構成に使用する Geometry | 後続 Set への更新 |
|---|---|---|
| STABLE | 検証済みの収束値 | 開始時に利用可能な後続 Set の初期値 |
| GEOMETRY_CONVERGED | その Set の収束値 | なし |
| NOT_CONVERGED | 条件を満たす最良の暫定値、なければその Set の初期値 | なし |
| INCOMPLETE | 取得終了時に指定本数に達しなかった端数。フィットせずその Set の初期値を使用 | なし |

初期値にできる STABLE がまだなければ v0 を使います。並列実行中に他の Set が STABLE になっても、既に始めた Set をやり直すことはありません。

## 途中で停止した場合

取得側の `runs/run-*/verification.json` が `passed=true` でも、Track Set の反復は続く場合があります。
反復を有効にした場合は `set_alignment/progress.json` の `state` と、検証後に出力される
`summary.json` を確認してください。終了コードが 0 のときだけ起動コマンド全体が成功しています。

- 取得終了後、画面上部で Alignment が処理中、失敗、状態不明のいずれかを確認できます。処理中も各タブを更新できます。取得終了後のマスク変更はできません。
- `bash run.sh` のコンテナが異常終了し、終了状態とスナップショットが読み出せる場合は `monitor.partial.html` を保存します。部分結果として閲覧でき、元のログや ROOT は残ります。強制終了などで終了状態が未記録の場合は作成できません。
- `set-worker.log` と `set_alignment/progress.json` で失敗理由を確認します。一時ファイルの削除時に「空でない」「使用中」が続いた場合は各 Set の終了時と全 worker 終了後に再試行します。最後まで残る場合は `cleanup_warning` を記録します。再構成・フィット・検証のエラーは引き続き失敗として扱います。
- `STABLE` の対象軸は各 Set の `calibration.json` の `fit.axes` で確認できます。Ry、Rz の不確かさが大きい場合は4軸で収束し、理由が `reason` に残ります。

Periodic Trigger の検証では、TF ごとの Trigger ID 対と、全層除外・ID 欠損・境界不変の監査記録を順に突き合わせます。異常を検出した層と全層除外は `builder/audit.jsonl` で確認できます。

## 監視データの再出力

取得が成功しても、Event display などの監視データが欠けたときは終了コードが非ゼロとなり、取得時のログと ROOT を残します。部分出力が可能なら `monitor.partial.html` に不足項目を表示します。原因を解消した後、取得やフィットをやり直さずに、リポジトリ直下から次のコマンドで別名の HTML を再生成できます。`CAPTURE_DIR` は該当する `capture-…` フォルダ、`RUN_DIR` はその中の `runs/run-…` フォルダを指します。出力先は新しいファイル名を指定します。

```bash
python3 -B -m visualization.mosaix.archive "$RUN_DIR" "$CAPTURE_DIR/monitor.recovered.html"
```

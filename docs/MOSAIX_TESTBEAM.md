# MOSAIX Testbeam 統合版

## 運転経路と対応範囲

- [Plane 06 挿入時の 6 層運転](MOSAIX_PLANE06.md) では P05 を物質として残し、P04 が L5 になる。

- [MOSAIX Run Control](MOSAIX_RUN_CONTROL.md) は外部 MXTF Sender を待ち受ける
  EICrecon 用 CLI と [Web GUI](MOSAIX_RUN_CONTROL.md#web-gui) を提供する。
  通常の設定では v0 で Mille Batch を保存する。[実測オンライン補正](MOSAIX_MEASURED_ONLINE.md) では検証後に版を切り替える。Operator Stop 時は
  受付済み TF の処理完了と外部ストリームの完了を分けて確認する。
- 下記の独立プロセス試験では Pede と品質評価を起動し、運転中に Geometry を更新する。
  [可変基準層と Y/Z/Rx の検証](MOSAIX_REFERENCES.md)、
  [Coarse/Fine の段階評価](MOSAIX_INTEGRATED.md)、
  [実測品質診断](MOSAIX_MEASURED_QUALITY.md)も参照。Offline の補正候補は
  Run Control の起動時に自動適用されない。
- [Web Monitoring](MOSAIX_HIT_MONITORING.md) は Run Control とは独立して起動する。
  新形式の Mille journal は採用順と PODIO の全 Resolved Track 中の番号を区別する。
  Run Control の verify は採否ログと Batch 受領記録の両方に照合する。
- L5 を使わない MXTF 入力は `active_layers=[0,1,2,3,4]`、mask 31。
  6 層 Geometry を維持したまま 5 層で受信、Tracking、Monitoring、PODIO 保存が可能。
  [5 層運転の手順](MOSAIX_FIVE_LAYER.md) では両同期方式を使え、L0/L4 を固定して
  L1〜3 の Y/Z を補正する。L5 は読み出さずに物質量と CellID を維持する。

## データ経路

1. 6 層 Geant4 と Digitization、Window Response から層別 MXCR を生成する。
2. Replayer が層ごとに ZeroMQ TCP PUSH、独立した TempTF Builder が PULL する。
3. Builder は既定の periodic-trigger または hit-correlation で TF を確定する。
   Builder が同じパッケージの MosaixMxtfSender を起動し、内部のパイプから
   1 TF ずつ MXTF に変換する。外部通信は ETZ1、encoding 3、ACK v3 の
   ZeroMQ REQ/REP。ACK は受信時点の検証結果を示す。
4. EICrecon の親 Timeslice で RawHit → クラスタ → RecHit を処理する。
   JEvent Unfolder の子 PhysicsEvent ごとに ACTS と曖昧性解消を行う。
   MosaixActsToTracks が全 Resolved Track を変換し、標準 podio が
   reconstructed.root を出力する。Alignment に採用されたものだけを
   MosaixMille に渡す。Pede と品質評価は別プロセスで動作し、承認後の
   TF 境界で Geometry Snapshot を切り替える。Web Server は ROOT Snapshot を読む。

[個別プロセスの起動・停止、Collection と ROOT の読み方](MOSAIX_PODIO.md)、
[Hit 同期と NestDAQ 移植時の境界](../mosaixReplayer/docs/hit-mxtf.md)、
[品質評価とロールバック](MOSAIX_LIFECYCLE.md) を参照。
同期の核は mxcr_local_time、hit_time、hit_buffer、hit_tf に分離してあり、
ZeroMQ と JSON の境界は direct_mxcr_zmq と hit_pipeline にある。

## 初回準備

Git、Bash、Docker（linux/amd64 対応）、ホストの Python 3 とブラウザを用意する。
以下は新規 clone 用。既存インストールでは同じ prefix と provider を再利用する。
出力は worktree 配下の新規ディレクトリに限定する。

```bash
git clone -b feature/mosaix-beamtest https://github.com/11kumaoka/EICTelescopeOnlineAlignment.git
cd EICTelescopeOnlineAlignment
unset TESTBENCH_CONTAINER TESTBENCH_IMAGE TESTBENCH_PLATFORM
export MILLEPEDE_PREFIX=/work/external/install
bash environment/run.sh python3 -B environment/setup_dependencies.py
bash visualization/mosaix/prepare.sh
```

ここで固定イメージと公式 Mille/Pede を使用する。既存の external/current を
利用する場合は `export MILLEPEDE_PREFIX=/work/external/current` とする。
次の処理は [固定版 provider の手順](ONLINE_ALIGNMENT_CHECKPOINT.md#実-eicrecon-への接続)
を分離ビルドに適用する。コンテナ本体にはインストールしない。

```bash
git clone https://github.com/eic/EICrecon.git external/provider-src
git -C external/provider-src checkout --detach 195966d41899800eaeca6fbafd63cd53735e6543
bash environment/run.sh bash -ec '
  t=/work/localDetEICrecon/experimental/telescope
  patch -d external/provider-src -p1 < "$t/upstream_support/eicrecon/aligned-detector-element.patch"
  cmake -S external/provider-src -B build/provider -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_CXX_FLAGS="-I$t/alignment"
  cmake --build build/provider --target algorithms_tracking_library -j2
  test ! -e result/libalgorithms_tracking.so
  cp "$(find build/provider -name libalgorithms_tracking.so -print -quit)" result/libalgorithms_tracking.so
'
bash environment/run.sh bash -ec '
  cmake -S localDetEICrecon/experimental/mosaix_digitization -B build/digi
  cmake --build build/digi -j2
  cmake -S localDetEICrecon/experimental/telescope -B build/step1 \
    -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=ON \
    -DTELESCOPE_BUILD_MOSAIX_SPLITTING=ON -DTELESCOPE_BUILD_MOSAIX_MONITORING=ON \
    -DTELESCOPE_BUILD_MILLE_PROBE=ON -DTELESCOPE_BUILD_STREAMING_SERIALIZATION=ON \
    -DTELESCOPE_BUILD_ZMQ_EVENT_SOURCE=ON -DTELESCOPE_BUILD_ZMQ_TRANSPORT=ON
  cmake --build build/step1 -j2
  ctest --test-dir build/step1 --output-on-failure
  for suite in validation validation/mosaix_geometry mosaixReplayer/tests simulation/_timing_reference/tests studies/alignment_statistics; do
    python3 -B -m unittest discover -s "$suite"
  done
'
```

## シミュレーションと独立プロセス実行

以下はホストで実行する。事前生成済みの result/e2e を使う場合は
src=result/e2e と設定し、simulate だけを省略する。既存の samples.json は
独立データへの絶対パスを含むため、新規 PC では評価用データも生成する。

```bash
driver=validation/run_mosaix_testbeam.sh
src=result/testbeam-input
out=result/testbeam-run
bash environment/run.sh bash "$driver" simulate "$src"
bash environment/run.sh bash "$driver" prepare "$src" "$out"
for mode in periodic-trigger hit-correlation; do
  for w in 1 4; do
    bash environment/run.sh bash "$driver" run "$src" "$out" "$mode" "$w" || break 2
  done
done
bash environment/run.sh bash "$driver" compare "$src" "$out"
```

- simulate は [周期入力の手順](MOSAIX_PERIODIC_E2E.md) の small 32 TF、
  full 7200 TF、独立な評価用 14400 + 9600 粒子を処理する。
- prepare は同一 Response ROOT から周期 Trigger を含まない Zero Suppression
  入力を生成する。Heartbeat は 120 窓ごと。100 ms の校正と後続検証を用いる。
  全層の初期時刻が同じため期待オフセットは 0。別途、非ゼロオフセットを
  [4 層・6 層試験](../mosaixReplayer/docs/hit-mxtf.md) で検証できる。
- run の既定値は periodic-trigger、4 workers。統合試験では Python が
  Replayer、Builder、EICrecon、Pede、品質 Worker を別々に起動する。
  入力ファイルは planes.json に記録する。訓練 JSONL は品質評価および照合に使う。
  Hit 同期では TF を確定後に層番号で安定ソートし、ソケットの到着順に依存する
  Hit 番号の揺れを防ぐ。層内の補正済み Window 順、重複 Pixel を維持する。
  送信は 1900、2100、3100、4200、5800、7200 の各境界で進捗と承認を確認して
  再開し、最後に EOS を送る。正常終了を確認してから Worker を停止する。
- ヒットの到着順が保証されたこの試験に限り、hit-lag-windows を 0、
  周期方式の progress-windows を 0 に設定する。実機では測定した許容遅延を
  適用する。手動で切り替える場合は [個別起動手順](MOSAIX_PODIO.md#個別起動)
  の planes.json に sync_mode を hit-correlation、各層の active_gta を
  0〜11 の配列、zero_suppression を true と設定し、file を hit-planes の
  対応ファイルに切り替える。Builder に
  `--sync-mode hit-correlation --hit-lag-windows 0 --calibration-timeout-ms 300000`
  を追加する。タイムアウトは負荷の高い統合試験での実時間上限。
- compare は periodic1、periodic4、hit1、hit4 の物理イベント、Track と
  Mille 方程式を安定した識別子で比較する。試験中は Python の -O を使わない。
  各ディレクトリに reconstructed.root、monitoring.root、children.jsonl、
  tracks.jsonl、mille、snapshots、mailbox、builder、podio.json が残る。

## Web Monitoring

run の実行中に最初の latest.json が生成された後、ホストの別端末で起動する。
完了済みのスナップショットも同じ方法で開ける。

```bash
python3 -B visualization/mosaix/server.py --snapshots result/testbeam-run/hit4/snapshots --port 8080
```

http://127.0.0.1:8080/ を開き Hits、Correlations、Data Quality、Tracks、
Alignment の各タブを確認する。Ctrl+C で Web Server を停止する。
[実測 4 層の手順](../mosaixReplayer/docs/mxcr-193254.md) で取得した
measured/frames.jsonl を使って、追加の PODIO とクラスタ照合も行える。

```bash
bash environment/run.sh python3 -B -m validation.check_mosaix_integration \
  --measured result/profile/measured/frames.jsonl --output result/measured-integration
```

## 性能指標の解釈

compare が出力する TF/s は最初の MXCR 受信から、送受信 EOS または最終
Track 取得の遅い方まで。較正と品質評価の制御待ちを含む。ROOT の最終 close は
含めない。遅延の起点は Builder が TF の確定を進めたチャンクの受信時刻。
終点は ACK または子 JEvent での標準 Track 取得で、後者は子がある TF のみ。
peak_pending_ack は Builder のパイプ書込完了数と受領 ACK 数の差の最大値で、
ZeroMQ ソケット内部の深さとは異なる。RSS は Linux のプロセス別ピーク。
Web、Pede、品質評価用の別プロセスは含まない。長時間の飽和試験、実機の
遅延分布、Queue 別の計測、JSON 監査書込量の削減は今後の課題。

### 統合時の測定例

固定イメージ上の 7200 TF、6 層、50 µs × 12 窓。周期方式は空 DATA も含み、
Hit 方式は Zero Suppression 有効で Trigger なし。複数の試験を同じホストで
並行実行したため、レートの差から方式や worker 数の優劣を判断できない。

| 方式 | workers | TF/s | ACK P95 ms | Track 取得 P95 ms | 最大 ACK 待ち | EICrecon / Builder RSS MiB |
|---|---:|---:|---:|---:|---:|---|
| Periodic | 1 | 30.92 | 655.6 | 692.6 | 10 | 445.1 / 55.0 |
| Periodic | 4 | 34.71 | 634.5 | 674.6 | 21 | 455.1 / 54.6 |
| Hit | 1 | 65.57 | 6652.5 | 6678.7 | 715 | 444.3 / 91.3 |
| Hit | 4 | 67.37 | 7684.1 | 11146.7 | 662 | 457.6 / 91.6 |

全条件で最後の ACK 待ちは 0。全 TF の送信前投影を独立した参照データと比較し、
33117 Pixel の順序と所属が一致した。5552 PhysicsEvents、5304 Tracks、4453 件の
Mille 方程式が一致し、TF 2100 から同一の v1 を適用した。
Pede は全条件で完全バッチ 4 件ずつに bad measurements 警告を返した。
既存のシミュレーション専用の許可と独立品質判定を適用した。実機適用前に
警告と Hit 方式の滞留を調べる必要がある。長い裾を調べる際は再送を等速にし、
校正直後の一括解放、Sender、EICrecon の各待ちを分けて記録する。

# MOSAIX PhysicsEvent の標準 PODIO 出力

新規 PC への導入と同期方式の切替は [Testbeam 統合手順](MOSAIX_TESTBEAM.md) を参照。

## 出力契約

MosaixTracking が登録する MosaixActsToTracks は、Ambiguity Solver の
MosaixResolvedActsStates と MosaixResolvedActsTracks を入力として EICrecon
の ActsToTracks を呼ぶ。MosaixAlignmentTrackSelection は並列の利用者であり、
選別結果は出力条件に含めない。書き込みは標準 podio プラグインが担当する。
1 entry が子 PhysicsEvent に対応する。Track が 0 本でも保存する。
子のない TF は events に entry を作らない。

| Collection | 固定 Docker の要素型 |
|---|---|
| EventHeader | edm4hep::EventHeader |
| MosaixRawHits | edm4eic::RawTrackerHit |
| MosaixRecHits | edm4eic::TrackerHit |
| MosaixMeasurements | edm4eic::Measurement2D |
| MosaixSeeds | edm4eic::TrackSeed |
| MosaixSeedParameters | edm4eic::TrackParameters |
| MosaixTrajectories | edm4eic::Trajectory |
| MosaixTrackParameters | edm4eic::TrackParameters |
| MosaixTracks | edm4eic::Track |
| MosaixTrackLinks | edm4eic::MCRecoTrackParticleLink |

最後の型は Track から edm4hep::MCParticle への podio::Link の別名。
EDM4eic 8.7 以降用で、MXTF に MC 情報がないため空。以下のコマンドは固定環境用。
Track → Trajectory → Seed / TrackParameters、Track → Measurement → RecHit
→ RawHit をたどれる。クラスタの全 RawHit は Frame 内の hits の
firstChildRawHitIndex から parentRawHitIndices の要素数分だけ連続する。
RawHit の直接 Relation は先頭を指す。

Frame の MosaixPhysicsEvent 文字列を JSON として読み、run, tfID, eventID
で照合する。physicsEventNumber は同じ entry の EventHeader.eventNumber で、
スレッド間の処理順に依存する。eventAlignment=1 では alignmentVersion と
inputSequence を含む。実際の補正値は同じ実行の mailbox/v*.json と
mille/v*.surfaces.json を参照する。Geometry は CKF と同じ子の Context を用いて
参照点位置を評価する。χ² と NDF は ACTS Track の値を保存する。
固定版で ACTS 内部単位のままの時刻は ns に換算し、誤差には ns² の
パラメータ分散の平方根を使う。フィットの時刻は粒子到着時刻の実測値ではない。

## ビルドとシミュレーション

ホストの beamtest 直下で固定イメージを起動する。environment/run.sh は標準入力を
転送しないため、手動で操作する場合は次の方法でコンテナに入る。

```bash
MILLEPEDE_PREFIX=/work/external/current bash environment/run.sh bash -c 'hostname; exec sleep 86400'
# 別の端末で、表示されたコンテナ ID を設定
cid=ここにコンテナIDを入れる
docker exec -it "$cid" bash -lc 'cd /work && exec bash'
```

終了後はホストで `docker stop "$cid"` を実行する。バッチ実行では下記のコマンドを
スクリプトに保存し、ホストから
`MILLEPEDE_PREFIX=/work/external/current bash environment/run.sh bash /work/スクリプト名`
で直接実行してもよい。

以後は同一コンテナの /work で実行する。[統合ビルド](MOSAIX_BEAMTEST_ALIGNMENT.md)
の CMake 設定と [Mille の準備](MOSAIX_MILLE.md) を使う。
既に準備済みなら次のコマンドで更新できる。

```bash
export PYTHONDONTWRITEBYTECODE=1
export LD_LIBRARY_PATH="$MILLEPEDE_PREFIX/lib:$LD_LIBRARY_PATH"
b=/work/build/step1
cmake --build "$b" -j2
ctest --test-dir "$b" --output-on-failure
src=/work/result/e2e
r=$(mktemp -d /work/result/podio.XXXXXX)
echo "$r"
```

既存の 6 層シミュレーションを使う場合は src をそのまま使う。
新規生成する場合は [周期トリガー再生の手順1〜3](MOSAIX_PERIODIC_E2E.md)
に従い、独立した作業ディレクトリに small (32 TF) と full (7200 TF) を生成する。
generate_beam → mosaix_geant4 → mosaix_digitization の照合用出力と、
同じ Geant4 入力に対する timeframe_composer → timeframe_response →
validation.check_periodic_mxcr を実行する。6 本の full/mxcr/plane*.mxcr と
照合用 full/built/frames.jsonl ができる。新しいディレクトリを src に設定し、
同資料手順4の prepare を一度だけ実行して独立評価用サンプルを登録する。
品質評価の入力は訓練データとは別の Geant4 サンプルである。

## 自動実行と読み戻し

```bash
python3 -B -m validation.check_mosaix_podio --frames "$src/small/built/frames.jsonl" --output "$r/check"
for w in 1 4
do
  python3 -B -m validation.check_mosaix_lifecycle --root "$src" --mode convergence \
    --mxtf --monitor --stream-podio --workers "$w" --output "$r/w$w" || break
done
python3 -B -m validation.mosaix_stream "$r/w1" "$r/w4"
```

小規模試験は ROOT 有無、1/4 workers、同一クラスタへの 5 µm の変位、
3/4/6 層ヒットの追加ケースを比較する。小規模試験だけは MXTF を直接送る。
全経路試験の Replayer は標準入力から送出上限 TF 数と EOS だけを受け取り、
6 本の MXCR ファイルを先頭から順に TCP PUSH する。同期停止位置の検索は
mxcr_six_periodic.json 固有の 12 windows/TF、初期 tick 0 用。
データが順序通り到着するシミュレーションに限り progress-windows=0 を指定し、
6 本の閉じトリガーが揃ってから猶予時間を置く。既存 Builder が生成した TF
を MosaixMxtfSender が MXTF FlatBuffers に変換し、ZeroMQ REQ/REP で送信する。
ACK は受信確認である。完了は EOS、プロセス終了、ROOT 読み戻しで確認する。
training.jsonl は品質検査と Builder 出力の比較用。再生元は planes.json に記録する。

各出力の replay.json の receiver、transport.json の builder と replayer、
workers.json の pede と quality が起動引数。replay.json の sender は Builder が
内部起動するコマンドで、手動で二重起動しない。proof.json は自動更新の境界、
verified.json は Monitoring の照合、podio.json は読み戻し統計を記録する。

```bash
python3 -B - "$r/w4/reconstructed.root" <<'PY'
import sys, json, ROOT
from podio import root_io
ROOT.gSystem.Load('libedm4eic')
reader = root_io.Reader(sys.argv[1])
for f in reader.get('events'):
    m = json.loads(str(f.get_parameter('MosaixPhysicsEvent')))
    print(m['run'], m['tfID'], m['eventID'], m['alignmentVersion'], f.get('MosaixTracks').size())
PY
```

## 個別起動

手動で確認する場合は、同じコンテナの同じ bash から起動する。作業ディレクトリは
/work。以下の o は新規ディレクトリで、上の自動実行と別に用意する。
手動操作では Worker の状態を確認してから次の境界まで送る。
同じ条件での繰り返し試験には、待機と失敗判定を含む上記自動実行を推奨する。

```bash
o=$(mktemp -d /work/result/manual.XXXXXX)
box=$o/mailbox
cfg=/work/calibration/alignment/config
ep=ipc://$o/mxtf.sock
cp "$src/inputs/startup.xml" "$o/reconstruction.xml"
python3 -B - "$src" "$o" "$cfg" <<'PY'
from pathlib import Path
import sys
from calibration.alignment.mosaix_approval import read, publish
from calibration.alignment.mosaix_quality import WARNING
from validation.check_direct_mxcr import endpoints
src, o, cfg = map(Path, sys.argv[1:])
rules = read(cfg/'mosaix_quality.json')
rules.update(allowed_warning=WARNING, lifecycle=read(cfg/'mosaix_lifecycle.json'),
             samples=read(src/'inputs/samples.json'))
publish(o/'policy.json', rules)
layers = [dict(layer=i, endpoint=e, gta_to_logical_tile=list(range(12)))
          for i, e in enumerate(endpoints())]
sources = [dict(layer=i, file=str(src/f'full/mxcr/plane{i}.mxcr'), chip=f'sim-plane{i}',
                method='connect', endpoint=l['endpoint']) for i, l in enumerate(layers)]
publish(o/'planes.json', dict(layers=layers, sources=sources))
PY
```

### EICrecon

```bash
cols=EventHeader,MosaixRawHits,MosaixRecHits,MosaixMeasurements,MosaixSeeds,MosaixSeedParameters,MosaixTrajectories,MosaixTrackParameters,MosaixTracks,MosaixTrackLinks
LD_LIBRARY_PATH="$b:$LD_LIBRARY_PATH" JANA_PLUGIN_PATH="$b:$JANA_PLUGIN_PATH" \
LD_PRELOAD=/work/result/libalgorithms_tracking.so eicrecon \
 -Pplugins_to_ignore=default -Pnthreads=4 \
 -Pplugins=log,TelescopeStreaming,dd4hep,evaluator,acts,algorithms_init,beam,MosaixSplitting,MosaixTracking,MosaixMille,podio,MosaixChildAudit,MosaixMonitoring \
 -Pdd4hep:xml_files="$o/reconstruction.xml" -Pacts:MaterialMap= -Pmosaix_seed_tracks=1 \
 -PMosaixSplitting:eventAlignment=1 -PMosaixSplitting:alignmentConfig="$cfg/mosaix_yz.json" \
 -PMosaixSplitting:MosaixHitReconstruction:enableClustering=1 -PMosaixTracking:MosaixCKF:Chi2CutOff=15 \
 -Ptelescope_zmq_source:run_id=simulation-manual -Ptelescope_zmq_source:run_number=42 \
 -Ptelescope_zmq_source:ready_file="$o/ready.json" -Ptelescope_zmq_source:eos_file="$o/eos.json" \
 -Ptelescope_zmq_source:progress_file="$o/progress.json" -Ptelescope_zmq_source:progress_interval_events=50 \
 -Ptelescope_zmq_source:alignment_mailbox="$box" -Ptelescope_zmq_source:mosaix_quality_policy="$o/policy.json" \
 -Ptelescope_zmq_source:mosaix_simulation=1 -Ptelescope_zmq_source:allow_simulation_warning=1 \
 -PMosaixMille:versioned=1 -PMosaixMille:acceptedTracksPerBatch=1000 -PMosaixMille:output="$o/mille" \
 -Ppodio:output_file="$o/reconstructed.root" -Ppodio:output_collections="$cols" \
 -Pmosaix_tracking_audit:output="$o/tracks.jsonl" -Pmosaix_child_audit:output="$o/children.jsonl" \
 -Pmosaix_child_audit:check_seeds=1 -PMosaixMonitoring:trackEnabled=1 \
 -PMosaixMonitoring:snapshotEnabled=1 -PMosaixMonitoring:snapshotDirectory="$o/snapshots" \
 -PMosaixMonitoring:output="$o/monitoring.root" "mosaix-mxtf-ack:$ep" > "$o/eicrecon.log" 2>&1 &
reco=$!
```

### Millepede-II と品質評価

ready.json ができてから実行する。警告の許可は既存のシミュレーション検証専用。
実測データの承認条件には使わない。

```bash
cat "$o/ready.json"
python3 -B -m calibration.alignment.versioned_pede --mosaix --batches "$o/mille" \
 --jobs "$box/jobs" --build "$b" --tracks 1000 --timeout 120 > "$o/pede.log" 2>&1 &
fit=$!
python3 -B -m calibration.alignment.mosaix_lifecycle --mailbox "$box" --batches "$o/mille" \
 --policy "$o/policy.json" --training "$src/inputs/training.jsonl" \
 --base-config "$src/inputs/base.json" > "$o/quality.log" 2>&1 &
quality=$!
```

### TempTF Builder と MXTF Sender

```bash
python3 -B -m mosaixReplayer.direct_mxcr_zmq --input-config "$o/planes.json" \
 --output-dir "$o/builder" --mxtf-sender "$b/streaming_zeromq/MosaixMxtfSender" \
 --output-endpoint "$ep" --run-number 42 --mxtf-ready "$o/ready.json" \
 --idle-ms 600000 --progress-windows 0 --timeout-ms 5000 > "$o/builder.log" 2>&1 &
builder=$!
```

### MXCR Replayer と停止

builder/ready.json を確認し、次のコマンドで FIFO を開く。

```bash
cat "$o/builder/ready.json"
mkfifo "$o/control"
python3 -B -m validation.replay_periodic_planes "$o/planes.json" < "$o/control" &
tx=$!
exec 3>"$o/control"
echo 1900 >&3
cat "$o/progress.json" "$box/lifecycle.json"
```

毎回 progress.json の data_messages_emitted が指定数に達し、次の条件が成立してから
右欄のコマンドを一つずつ実行する。Builder の無通信タイムアウトは 600 秒。

| 確認する状態 | 操作 |
|---|---|
| 1900、validating または parent-0.json あり | `echo 2100 >&3` |
| 2100、mailbox/parent-0.json あり | `echo 3100 >&3` |
| 3100、mailbox/post-v1.json の confirmed が true | `echo 4200 >&3` |
| 4200、no_significant_improvement | `echo 5800 >&3` |
| 5800、converged | `echo 7200 >&3` |
| 7200、全 TF 送出済み | `echo EOS >&3` |

```bash
exec 3>&-
wait "$tx"
wait "$builder"
wait "$reco"
cat "$o/eos.json" "$o/builder/summary.json"
```

各 complete.json に対応する mailbox/jobs/v*-batch-*/result.json の計算終了後、
常駐 Worker を停止し、出力を読み戻す。

```bash
kill "$fit" "$quality"
python3 -B -c 'import sys; from pathlib import Path; from validation.check_mosaix_podio import verify; verify(Path(sys.argv[1]))' "$o"
```

中断時は起動済みの PID だけを指定して kill する。EOS 前の ROOT は未完了として扱う。

## 固定イメージでの検証記録

既存の result/e2e のシミュレーションを使用した。小規模試験では 32 TF に
同一クラスタ 2 件と 3/4/6 層ヒットの 3 件を加え、37 TF、31 PhysicsEvents、
27 Resolved Tracks、22 採用、Track なし 4 件。1/4 workers、ROOT 有無の
全条件で、発行順依存の番号を除いた監査内容が一致した。

| 全経路の項目 | 1 worker | 4 workers |
|---|---:|---:|
| EOS 前に発行した TF | 7200 | 7200 |
| PhysicsEvents (v0 / v1) | 1626 / 3926 | 1626 / 3926 |
| 子 RawHits / RecHits | 32635 / 32585 | 32635 / 32585 |
| Seeds / Resolved Tracks | 5552 / 5304 | 5552 / 5304 |
| Track なし | 248 | 248 |
| Alignment 採用 | 4453 | 4453 |
| outlier / measurementCount による選別外 | 628 / 223 | 628 / 223 |

TF 2100 から v1。両実行の Snapshot、子イベント、Track、イベントに対応付けた
Mille 方程式が一致した。1,000 本単位の完全バッチは各 4 個。
v0 の 296 本と v1 の 157 本はバージョン境界と EOS で incomplete として保存される。
各完全バッチで Pede が status 1 の `Ended with warnings (bad measurements)` を返した。
既存のシミュレーション用ポリシーが許容する警告で、独立サンプル評価と更新後確認を
経て converged に到達した。実測での品質保証や警告原因の特定は行っていない。

## Step 1 — Alignment進捗の統合

上記の versioned 実行で Run ごとに一意な `telescope_zmq_source:run_id` を指定する。
固定環境の PODIO 1.7 では同一ファイルの複数カテゴリを読み書きできる。
標準 podio プラグインが `reconstructed.root` を閉じ、EOS とすべての完全
Batch の Worker 終了を確認してから、固定環境の /work で次を実行する。

```bash
python3 -B -m calibration.alignment.mosaix_progress "$o"
```

入力は同一実行の `reconstructed.root`、`mille/`（journal、stats、surfaces、
receipt とバイナリ）、`mailbox/`（active、各版の状態、jobs の result）。
Tracking Audit は不要。旧形式の出力には選択前の index がないため再実行が必要。
元ファイルを保持し、一時ファイルに書いた全 entry を読み戻し、照合後に
`aligned.root` として公開する。既存の出力は上書きしない。
実行中の ROOT への追記や別 Writer からの同時アクセスは行わない。
標準出力の入力カテゴリは events のみを想定する。全 Track の対応表が
メモリに収まる規模で用いる。

| カテゴリ | Frame parameter | 内容 |
|---|---|---|
| events | MosaixRunID | ソースの Run ID 文字列。元 ROOT にも保存 |
| events | MosaixPhysicsEvent | 既存 JSON の run、tfID、eventID、alignmentVersion、inputSequence |
| events | MosaixAlignmentTracks | MosaixTracks と同じ順・同じ長さの JSON 配列。各要素は track_index、accepted、batch_id、record |
| alignmentBatches | MosaixAlignmentBatch | 完全・未完了とも 1 Batch に 1 Frame。JSON 形式の結果と適用履歴 |

Track のキーは Run ID、run、tfID、eventID、track_index。ROOT entry 順と
physicsEventNumber には依存しない。選択前の resolved 順に並ぶ判定から
採用された index を取り出し、選択済み Track の順に使う。Mille receipt の
既存の track_index は選択後の番号で、podio_track_index が ROOT 内の番号。
journal の batch_record と receipt の record は同じバイナリ内の 0 始まりの
番号。journal の record は版内通番なので区別する。不採用なら batch_id と
record は null。採用されていても未完了 Batch では Fit に使われない。

batch_id には既存の fit_id を使う。Run ID、run、入力 snapshot の SHA-256、
版内の batch_sequence から生成される。各 Track の実際の所属はレコード確定時
に記録されるため、同一イベントが複数 Batch にまたがる場合も照合できる。
並列度によって境界付近のメンバーが変わり得る。

- input_version、snapshot_sha256 は再構成時の版と snapshot。binary_sha256
  はその Batch 単独の Mille バイナリを識別する。
- record_count は保存本数。fit_tracks は完全 Batch の入力本数で、
  incomplete では 0。fit_status は incomplete、failed、fitted、
  fitted_with_warnings のいずれか。pede_status と message も保存する。
- applied は実際の Geometry 発行履歴で判定する。適用時の output_version
  は発行版、未適用なら入力版。後続 Batch の更新を遡って含めない。
  rollback はこの出力版が戻された場合の親版、復元元、再発行版、時刻とシーケンス。
- layers は L0〜L5 の順。translation_mm、translation_error_mm、
  rotation_rad、rotation_error_rad はグローバル XYZ の配列。
  L1〜L4 の Y/Z 並進だけを評価し、未評価の値と誤差は null。
  cumulative_mm は初期 Geometry から出力版までに実際に適用した並進で、
  移動していない軸の値は 0。独立 Fit の入力に過去のレコードを加えない。
  mailbox を持たず jobs/ のみを使う単独 Fit には `--fit-only` を指定し、
  この場合は累積値が不明のため null とする。

### 再現試験

上記の自動実行で作った、まだ統合していない各ディレクトリに対して実行する。
検証コマンドが統合も行う。Rollback は [Lifecycle](MOSAIX_LIFECYCLE.md)
の monitor 有効の専用試験出力を指定する。

```bash
for w in 1 4
do
  python3 -B -m validation.check_mosaix_progress "$r/w$w" || exit 1
done
python3 -B -m validation.check_mosaix_progress "$r/multi" --multi
python3 -B -m validation.check_mosaix_progress "$r/rollback"
python3 -B -m unittest validation.test_mosaix_progress
```

multi は試験用に 3 本で封印し、同じ子の 2 Tracks が境界をまたぐ場合と
少数入力による Fit 失敗を検証する。通常の収束試験は 1,000 本で実施する。

# Step 5　Hit同期でのMXCR受信からEICreconまで

既存の [直接入力](direct-mxcr-tf.md) に `--sync-mode hit-correlation` を追加した。
省略時は `periodic-trigger`。Hit同期にはMXTFと現在の受信プロセスのreadyファイルが必要。
MXTFのFlatBuffersスキーマ、ACK v3、EICreconのイベントソースは共通。

## 再現手順

リポジトリ直下で固定EIC Dockerを使う。出力先は毎回新規ディレクトリを指定する。

```sh
mkdir -p result/sync5
bash environment/run.sh cmake -S localDetEICrecon/experimental/telescope -B build/hit \
  -DCMAKE_BUILD_TYPE=Release -DTELESCOPE_BUILD_MOSAIX_SPLITTING=ON \
  -DTELESCOPE_BUILD_MOSAIX_MONITORING=ON -DTELESCOPE_BUILD_STREAMING_SERIALIZATION=ON \
  -DTELESCOPE_BUILD_ZMQ_TRANSPORT=ON -DTELESCOPE_BUILD_ZMQ_EVENT_SOURCE=ON
bash environment/run.sh cmake --build build/hit -j3 --target TelescopeStreaming \
  MosaixMxtfSender MosaixTimeframeSender MosaixParentAudit MosaixSplitting \
  MosaixChildAudit MosaixTracking MosaixMonitoring
bash environment/run.sh python3 -B -m validation.check_hit_mxtf --output result/sync5/six --seconds 6
bash environment/run.sh python3 -B -m validation.check_hit_mxtf --output result/sync5/four --seconds 6 --four
bash environment/run.sh python3 -B -m validation.check_hit_mxtf --output result/sync5/beam6 --seconds 3 --beam-hz 2500
bash environment/run.sh python3 -B -m validation.check_hit_mxtf --output result/sync5/beam4 --seconds 3 --beam-hz 2500 --four
bash environment/run.sh python3 -B -m validation.check_direct_mxtf --build build/hit --output result/sync5/periodic
bash environment/run.sh python3 -B -m unittest discover -s mosaixReplayer/tests
bash environment/run.sh python3 -B -m unittest discover -s validation -p 'test_timeframe*.py'
```

[統合試験](../../validation/check_hit_mxtf.py) は同一コンテナ内に
EICrecon、Python Builder、C++ MXTF Sender、MXCR Replayerを別プロセスで起動。
層別TCP PUSH/PULLと下流TCP ACKを使用する。固定JANAで親監査とPhysicsEventを併用する場合は、
既存の MosaixMonitoring が提供するTimesliceFoldの経路修正が必要。
これを省いた予備試験では親監査に子イベントが渡り停止した。

### Builder単独の起動例

```sh
python3 -m mosaixReplayer.direct_mxcr_zmq --sync-mode hit-correlation \
  --input-config "$input_cfg" --output-dir "$out" --run-number 42 \
  --output-endpoint "$endpoint" --mxtf-ready "$ready" \
  --mxtf-sender build/hit/streaming_zeromq/MosaixMxtfSender \
  --reference-layer 0 --offset-radius 512 --calibration-min-pairs 20 \
  --calibration-buffer-ms 100 --calibration-timeout-ms 10000 \
  --tf-width-us 600 --hit-lag-windows 4
```

入力設定は active_layers の昇順に layers を列挙する。4層は [0,1,2,4]、6層は [0,1,2,3,4,5]。
各層の設定例を示す。

```json
{"layer":0,"endpoint":"tcp://127.0.0.1:5500","active_gta":[1],"zero_suppression":true,
 "gta_to_logical_tile":[1,0,2,3,4,5,6,7,8,9,10,11]}
```

active_gta と zero_suppression は層ごとに必須。MXCRヘッダの tiles と
acquisition.zero_suppression または直下の zero_suppression があれば突合し、
省略時は入力設定を採用する。40 MHz、2000クロックの例では受信側の integration_window_ps は
50000000。DATAのタグとチェックサムは plane0-20261217 プロファイルを使用。
非対応GTA、クロック不一致、同期失敗、上限超過で処理を停止する。
再同期には新しいストリームを開始する。異常終了を正常EOSとして通知しない。

- 受信スレッドが最大32チャンクのキューを経由して [HitPipeline](../hit_pipeline.py) に渡す。
  満杯時は送信側に背圧がかかる。同期用の原データ保持上限は
  --max-buffer-records 2000000、--max-buffer-bytes 201326592。キューやPythonオブジェクトの
  メモリはこの原バイト数には含まれない。
- [Step 4](hit-tf.md) の位相推定を有効にし、全層の補正済みWatermarkで確定。
  初期分もTFID順に送信する。DATAの各Pixelだけを
  [Plane, 論理Tile, 列, 行, 補正Window − TF先頭] に射影する。
  空TFは hits=[]。4層では空TFにも active_layer_mask=23 を付ける。
  Trigger IDは生成しない。
- builder/parents.jsonl の frame.index がMXTFのTFID。calibration_id、begin、end、partial、
  coverage、recordsを記録する。各レコードのoffsetは元ファイルのバイト位置。
  local、corrected、first_hit、hits は元時刻とMXTF内のHit範囲を対応付ける。
  STATUSは監査だけに残す。HeartbeatとTRIGGERはHitを生成しない。
  builder/audit.jsonl に層設定、状態、Watermarkを記録する。
- events.jsonl は空TFを含む親のRawHit、時刻、RecHit数。children.jsonl はEvent Identification、
  tracks.jsonl はACTS fitと曖昧性解消の結果。reco.root は標準PODIO PhysicsEvent出力。
  EventHeader、MosaixRawHits、MosaixRecHits、MosaixMeasurements、MosaixSeeds、
  MosaixSeedParameters を指定。Step 5.1で追加した標準Track出力は下記を参照。
  monitor.root は別の監視出力。

## 固定Dockerでの結果

単一JANAスレッド、監査とPODIO出力を有効化。1層1 GTA、Zero Suppression有効、
積分50 µs、TF 600 µs、Heartbeat 100 ms、周期Triggerなし。
整数Offset [0,3,−2,5,−7,263] のうち有効層分がすべて一致した。
seed 1729、直線粒子、効率100%、ノイズなし、1粒子1層1 Pixel。
低負荷は初期較正に300粒子、以降100 Hz。高負荷は異なるWindowをランダムに選び、
3秒間で7500粒子とした。同一Windowで複数粒子が重なるビームや実測の性能は未評価。

|条件|TF|空TF|入力Pixel = RawHit = RecHit|同期前のPixel|識別イベント = fit = 解消後Track|
|---|---:|---:|---:|---:|---:|
|6層 低負荷6秒|10023|9263|5094|1800|849|
|4層 低負荷6秒|10002|9242|3396|1200|849|
|6層 2.5 kHz 3秒|5023|1068|45000|7411|7500|
|4層 2.5 kHz 3秒|5002|1047|30000|4963|7500|

同期前は最初の有効な較正区間を閉じるHeartbeatまでのローカルWindow 0〜9999。
全入力のTFID、Plane、ローカルと補正済みのWindow、CellIDを多重集合で比較し、
相対Window、RawHit時刻、欠損・重複なし、EOS、ROOTのeventsエントリ数とブランチを検査。
親のRawHitとRecHitの対応はMosaixParentAuditが検査する。低負荷試験ではWindow16の周回を含む。

### 性能

|条件|同期秒|全体TF/s|後半TF/s|受信→ACK 中央値 / P95 ms|予定終端→ACK P95 ms|ピークRSS KiB Builder / Sender / EICrecon|
|---|---:|---:|---:|---:|---:|---:|
|6層 低負荷|0.613|1648|1685|21.2 / 34.7|114.6|53020 / 31108 / 453632|
|4層 低負荷|0.549|1640|1701|18.8 / 44.4|105.5|50252 / 31228 / 453064|
|6層 2.5 kHz|0.679|811|948|1504.8 / 1642.4|3137.8|57680 / 31232 / 456608|
|4層 2.5 kHz|0.607|833|1150|1969.7 / 2146.5|2953.1|53316 / 31232 / 455808|

同期は最初のチャンク受信から較正済みBatchの取得まで。全体レートは初回受信からSender終了まで。
後半はTF開始時刻が2秒以上かつ収録終了15 ms前より早い区間。最初と最後のACK間の
TFID差を経過時間で割った。Heartbeat一括解放により短い区間の観測レートには揺らぎがある。
builder/latencies.jsonl の確定を進めたチャンク受信から builder/acks.txt のACK確認までを
同一Linuxコンテナの単調時計で計測。予定終端は最初の受信を起点に等速再生のTF終端を換算した近似値で、
Heartbeat待ちや受信前の滞留も反映する。ACK時刻はTracking完了時刻とは異なる。
RSSはBuilderとSenderがgetrusage、EICreconが50 msごとに取得したVmHWM。各プロセスのピークは非同時。
600 µs幅に相当する約1667 TF/sに低負荷の後半は追従した。
2.5 kHzでは処理待ちが増え、入力停止後の排出が必要だった。長時間連続運転の保証はない。

単体試験147件とTimeframe関連27件に合格。Periodic Triggerの既定経路では
ETFBとMXTFの通常、tick変更、公開後DATA挿入の比較で各3 TF、Hit数0/8/5が一致した。

## Step 5.1　曖昧性解消後のTrackをPODIOに保存

MosaixTracking の [MosaixActsToTracks_factory](../../localDetEICrecon/experimental/telescope/splitting/MosaixActsToTracks_factory.h)
から固定版の eicrecon::ActsToTracks を呼ぶ。入力は MosaixResolvedActsStates、
MosaixResolvedActsTracks、MosaixMeasurements、MosaixSeeds。Alignment用の選別は適用しない。
統合版では子の Alignment Context と ns 単位の時刻を使う。[出力仕様](../../docs/MOSAIX_PODIO.md) を参照。実測にも同じFactoryを使用できる。インストール版の変換処理は省略可能なMCポートを
nullにすると停止したため、イベントごとに非公開の空Collectionを渡す。
MC粒子や関連付けを生成せず、出力関連付けが空であることを検査する。
fitで用いる電子の質量・電荷仮説は従来のCKF設定に従う。

標準podioプラグインと MosaixTracking、MosaixSplitting を使用して以下を指定する。

```sh
-Pmosaix_seed_tracks=1 \
-Ppodio:output_file=reco.root \
-Ppodio:output_collections=EventHeader,MosaixRawHits,MosaixRecHits,MosaixMeasurements,MosaixSeeds,MosaixSeedParameters,MosaixTrajectories,MosaixTrackParameters,MosaixTracks,MosaixTrackLinks
```

`validation.check_hit_mxtf` の `--seconds 1 --beam-hz 2500` と同条件に `--four` を追加した試験で確認。
PODIO readerでeventsを再読込し、EventHeaderからchildren.jsonlを介して
(TFID, eventID) ごとにtracks.jsonlのresolvedTracksと照合する。
件数、Seed・Trajectory・TrackParameters・MeasurementからRecHitへの参照、
測定数、外れ値数、自由度を検査し、χ²、位置、運動量、局所座標、φ、θ、q/p、時間を
相対許容差2×10⁻⁶、絶対許容差10⁻⁷で比較する。
4層と6層で各2500本が合格。最大絶対差は位置6.39×10⁻¹² mm、運動量2.03×10⁻²¹ GeV未満、
θが4.38×10⁻⁸ rad未満。χ²とq/pの差は0。直線粒子のシミュレーションであり実測の精度評価は含まない。

[Step 6.1の段階別計測と等速再生結果](hit-performance.md)

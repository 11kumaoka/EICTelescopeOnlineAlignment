# Online alignment 段階Aの中間チェックポイント

`AlignmentService` は順序付き入力受付で完全な補正 snapshot を割り当てる。初期版は 0。候補の parent は有効版と一致し、新しい版は parent より大きく、開始 sequence は受付済み sequence より後である必要がある。保留できる候補は1件。指定境界以降の最初の受付で有効版が切り替わる。TF を分割する接続側は同じ Assignment を子へコピーする。処理中に保持する Assignment が snapshot の寿命を延ばす。補正 payload は値として所有し、継承済みの全補正を含めて渡す。

単体試験で sequence 10 と 12 に A、13 と 14 に B を割り当て、遅延した子が A を保持することを確認した。受付済み境界、重複候補、旧 parent、重複受付を拒否する。この試験は境界制御のみを対象とする。JANA 入力への接続、AlignmentContext factory、SVT adapter、ACTS と DD4hep の各経路の整合、同一 PID の再構成は未実装。

## 読み取り確認

```sh
git status --short --branch --untracked-files=all
git rev-parse HEAD
rg '^(Acts_DIR|EICrecon_DIR|JANA_DIR|ROOT_DIR|flatbuffers_DIR):' build/streaming_integration/CMakeCache.txt
```

## 試験コマンド

次のコマンドは利用可能な Linux x86-64 イメージ内で単体試験をコンパイルして実行する。

```sh
docker run --rm --platform linux/amd64 --network none \
  --mount "type=bind,src=$PWD,dst=/repo,readonly" -w /repo \
  67c914295a92 bash -lc 'c++ -std=c++20 -Wall -Wextra -Werror localDetEICrecon/experimental/telescope/tools/AlignmentServiceTest.cc -o /tmp/alignment-service-test && /tmp/alignment-service-test'
```

既存の build に対する `ctest --test-dir build/streaming_integration --output-on-failure` は、手元のイメージでは6件とも共有ライブラリの読み込みで失敗した。build の ACTS は 45.3.0、EICrecon は `195966d41899800eaeca6fbafd63cd53735e6543`。build は JANA 2026.03.01、ROOT 6.40.04、FlatBuffers 25.9.23 を参照し、手元のイメージにはそれぞれ 2026.02.00、6.38.00、24.12.23 がある。依存は変更していない。既存の実 Pede も Mille ライブラリのディレクトリを指定した後に `libTree.so.6.40` の読み込みで失敗した。ログは `/tmp/eic-alignment-checkpoint/baseline-ctest.log` と `/tmp/eic-alignment-checkpoint/pede-help.log`。

既存の NativeMilleModel はゼロ磁場で、ACTS material/process noise の割り当てがない幾何を対象とする。現時点の試験は実測 SVT の物理検証を含まない。段階Bの連続batchと非同期Pede、段階Cの別pass再処理、オンラインROOTの検証は未着手。

## 固定イメージでの環境復旧

使用イメージは `eicweb/eic_xl@sha256:67c914295a92396040c3051360d70786df9c1ee8458264ad0b83cd1a8ccf3d05` (`linux/amd64`)。Docker Image ID も同じ完全 SHA-256。既存の選択コンテナはなく、`environment/run.sh` がコマンドごとに起動した使い捨てコンテナを使用した。旧 CMakeCache と実行環境の照合は `result/online_alignment_runtime_20261213/{host-environment,old-runtime,acts-api}.log` に記録した。

| 依存 | 旧 streaming build | 固定イメージでの再 build |
| --- | --- | --- |
| ROOT | 6.40.04 | 6.38.00 |
| JANA | 2026.03.01 | 2026.02.00 |
| FlatBuffers | 25.9.23 | 24.12.23 |
| ACTS | 45.3.0 | 45.3.0 |
| EICrecon | `195966d41899800eaeca6fbafd63cd53735e6543` | 同じ revision |

旧 `external/current` の Pede と Mille は `libTree.so.6.40` 等が解決できなかった。DESY の取得が接続タイムアウトしたため、固定コミットを含む既存の clean clone をインストーラーの `--local-sources` で再利用した。新 prefix は `external/online_alignment_runtime_20261213_local/install`。Pede はそこにある `libMilleC.so` と固定イメージの `libTree.so.6.38` を解決した。Pede と両 Mille ライブラリの NEEDED、RUNPATH と実際の解決先は `new-runtime.log` に保存した。

cppzmq が `libzmq` target を参照し、固定イメージの CMake 検索ではパスのみ取得できる場合に、取得済みの header と library から imported target を追加した。既存の `libzmq` target がある環境ではその target を使用する。

### 読み取り確認

```sh
docker image inspect eicweb/eic_xl@sha256:67c914295a92396040c3051360d70786df9c1ee8458264ad0b83cd1a8ccf3d05 \
  --format '{{.Id}} {{json .RepoDigests}} {{.Os}}/{{.Architecture}}'
rg '^(Acts_DIR|EICrecon_DIR|JANA_DIR|ROOT_DIR|flatbuffers_DIR|Mille_DIR):' \
  build/streaming_integration/CMakeCache.txt build/online_alignment_runtime_20261213/CMakeCache.txt
```

### Build と検証

依存の再インストールや検証の再実行には、新しい workspace、build、結果パスを使用する。以下は今回使用したパス。

```sh
unset TESTBENCH_CONTAINER TESTBENCH_IMAGE TESTBENCH_PLATFORM
bash environment/run.sh python3 -B environment/setup_dependencies.py \
  --workspace external/online_alignment_runtime_20261213_local --local-sources external/src
export MILLEPEDE_PREFIX=external/online_alignment_runtime_20261213_local/install
bash environment/run.sh cmake -S localDetEICrecon/experimental/telescope \
  -B build/online_alignment_runtime_20261213 -DCMAKE_BUILD_TYPE=Release \
  -DTELESCOPE_BUILD_MILLE_PROBE=ON -DTELESCOPE_BUILD_STREAMING_SERIALIZATION=ON \
  -DTELESCOPE_BUILD_ZMQ_TRANSPORT=ON -DTELESCOPE_BUILD_ZMQ_EVENT_SOURCE=ON
bash environment/run.sh cmake --build build/online_alignment_runtime_20261213 -j2
bash environment/run.sh ctest --test-dir build/online_alignment_runtime_20261213 --output-on-failure
```

非 streaming 構成 `build/online_alignment_svt_20261213` も同じ prefix で Release build した。serialization option が OFF の構成でも `AlignmentServiceTest` の登録と通過を確認した。0→1→2、欠番境界、降順入力の拒否後の保留候補、子による旧 snapshot の単独所有と解放を検証する。

fixture では実 Pede が16レコードから Global Y を 0.150 mm、0.200 mm と推定し、独立 Schur 解と一致した。無雑音データの near-zero chi² 警告は既存検証が認識し、誤差再スケールは適用していない。実行 argv は `pede-fixture/command.json` にあり、新 prefix の絶対パスを記録した。closure の `mathematical_pede` も、通常の alignment と共通の `prefix()` と runtime environment を使う。

保存済み SVT シミュレーション入力 `result/native_smoke/raw/projection/channels.root` を実 EICrecon で再構成し、静的Aと Global Y +0.15 mm の静的XML Bでそれぞれ8事象、8 accepted tracks を確認した。出力は `svt-baseline/reco.root` と `svt-xml-reference-B/reco.root`。再構成のコマンド、監査、終了状態は各出力ディレクトリにある。

ACTS 45.3.0 の DD4hep converter は ElementFactory を受け取り、`DD4hepDetectorElement` の派生型を生成できる。実験用 `AlignedTGeoDetectorElement` は DD4hep 要素の派生型ではなく、固定イメージには参照先の `Aligned.hpp` もなかった。追加の DD4hep 要素は ACTS の仮想 transform を実装し、GeometryContext が immutable な snapshot の所有権を持つ。実行中に geometry 構造を更新しない。この接続は独立 probe にあり、インストール済み EICrecon provider は factory を受け取る公開拡張点を持たない。JANA の source と factory、全再構成経路、動的 navigation と同一 EICrecon PID での検証が引き続き必要。

streaming Release 構成の CTest は7件すべて通過した。登録は `ctest-list.log`、実行結果は `ctest.log`、共有ライブラリの解決は `plugin-runtime.log`。静的A/Bの ROOT 読み戻しでは、run 0 の event 1～8 と入力 Channel payload の一致を確認した。記録は `svt-root-readback.log`。既存 navigation audit は静的Aで通過した。

実 ACTS 幾何 probe の対象は L1 の DD4hep volume ID `272631839`。1プロセス内で sequence 0 に version 0、sequence 1 に version 1 を割り当て、中心が (300, 0, 0) mm から (300, 0.15, 0) mm に変わった。別コンテナで XML B を読み込んだ中心との差は各軸で 1e-9 mm 未満。両コンテナ内の probe PID はそれぞれ 1。座標と比較は `acts-geometry-final-{A,xml-B}.log` と `acts-geometry-comparison.log`。この試験に EICrecon の動的再構成は含まれない。

```sh
b=build/online_alignment_svt_20261213
bash environment/run.sh bash -c 'export LD_LIBRARY_PATH="/work/$1:$LD_LIBRARY_PATH"; exec "$1/TelescopeAlignmentGeometryTest" "$2" 272631839' \
  checkpoint "$b" result/native_smoke/controller/input/initial.xml
```

## JANA 入力境界の接続

ZeroMQ Source に補正サービスを注入した場合、DATA を JEvent に変換する受付処理で wire sequence を使って Assignment を固定する。JEvent がその snapshot を所有する。AlignmentContextFactory は要求された事象の Assignment を読み、同じ snapshot を GeometryContext に保持する。今回の Source は1 DATAを1 JEventに変換する。通常の plugin generator は補正サービスを注入しない。

固定ランタイムの単一・4 worker の Source 試験では、合成の64 DATA を sequence 32 で version 0 から 1 へ切り替えた。各事象の sequence、版、GeometryContext 内の補正値を確認し、既存の identity・payload・EOS の検証も維持した。ログは `result/online_alignment_jana_20261214/{build,ctest}.log`。実 SVT 再構成への context 伝播と同一 EICrecon PID の ROOT 比較は未実装。

## 実 EICrecon への接続

固定 EICrecon revision `195966d41899800eaeca6fbafd63cd53735e6543` の
`ActsGeometryProvider.cc` に
`localDetEICrecon/experimental/telescope/upstream_support/eicrecon/aligned-detector-element.patch`
を適用する。今回の分離 build では `git archive` で展開したソースに
`patch -p1` を適用し、固定イメージ内の CMake に
`-DCMAKE_CXX_FLAGS=-I/work/localDetEICrecon/experimental/telescope/alignment`
を渡して `algorithms_tracking_library` をビルドした。既存の EICrecon
インストールは保持した。起動時は、固定イメージの組み込み RPATH に先立って
この同一 ABI のライブラリを明示的にロードするため、起動プロセスに
`LD_PRELOAD` で分離 build の `libalgorithms_tracking.so` を指定する。

実行は通常の `eicrecon` CLI と `TelescopeStreaming`、`TelescopeTracking`、
`TelescopeMille` プラグインを使う。入力 URL は `telescope-zmq-ack:` の
既存形式。SVT の既知 Global Y 切替を有効にするパラメーターは次のとおり。

```text
-PTelescopeTracking:channelInput=true
-PTelescopeTracking:eventAlignment=true
-Ptelescope_zmq_source:alignment_volume=272631839
-Ptelescope_zmq_source:alignment_first_sequence=4
-Ptelescope_zmq_source:alignment_global_y_mm=0.15
```

volume は起動時に実 geometry で解決される。補正版 0 は起動 XML を参照し、
指定 sequence 以降は補正版 1 を割り当てる。出力される hit は公式の RawHit
復号を経由し、位置を snapshot の ACTS 要素で変換する。seed はこの hit を
使い、measurement、CKF、Mille の伝播・微分と監査には同じ事象の context
を渡す。補正版と sequence は audit と Mille report に記録する。
切替試験の Mille binary は診断用の file 出力で、Pede batch には使わない。
今回の接続対象は SVT の既知 Global Y 補正。

結果は `result/online_alignment_eicrecon_20261214/verification-3/`。
保存済み SVT シミュレーションの先頭8事象（run 0、event 1～8）を
同じ8事象の入力 ROOT に固定した。切替 run はコンテナ内 EICrecon PID 92。
sequence 0～3 を version 0、sequence 4～7 を version 1 で処理し、EOS 8
で終了した。8 ROOT entries、8 accepted tracks、8 Mille records。
各事象を対応する静的 XML A/B と照合し、ROOT の Channel payload、hit
の CellID と XYZ、track 位置・運動量・chi²・NDF、seed と smoothed states、
Mille binary のデコード行を確認した。数値比較許容差は絶対1e-5、相対1e-5。
L1 Global Y が +0.15 mm 変わることと、3 run すべてで navigation 監査が通る
ことも確認した。固定環境の CTest は7件通過。
ロードしたパッチ済みライブラリの実パスは
`verification-3/switch/loaded-tracking-library.log` にある。

同じ環境で新規出力に再試験するコマンド。

```sh
unset TESTBENCH_CONTAINER TESTBENCH_IMAGE TESTBENCH_PLATFORM
export MILLEPEDE_PREFIX=external/online_alignment_runtime_20261213_local/install
d=result/online_alignment_eicrecon_20261214
bash environment/run.sh ctest --test-dir "$d/telescope-build" --output-on-failure
bash environment/run.sh python3 -B "$d/verify.py" verification-new
```

比較スクリプトと全コマンド・出力はローカル結果ディレクトリに保持した。
単一 worker、1 DATA = 1 JEvent、ゼロ磁場・物質効果なしの既存
NativeMilleModel による保存 SVT シミュレーションの検証である。
自動 Pede、過去入力の再処理、実測 SVT の物理検証はこの実行の対象外。

## 4 worker と予定済みの連続更新

`-Ptelescope_zmq_source:alignment_plan=PATH` は、受付境界順に並んだ
JSON 配列を読み込む。以下は保存 SVT シミュレーション試験の例。

```json
[
  {"first_sequence": 3, "volume_id": 272631839, "translation_mm": [0, 0.15, 0], "rotation_vector_rad": [0, 0, 0]},
  {"first_sequence": 6, "volume_id": 272631839, "translation_mm": [0, 0, 0], "rotation_vector_rad": [0.001, 0, 0]}
]
```

更新は volume ID ごとに継承する。並進は Global mm。回転ベクトルは
Global 軸と角度をラジアンで表し、その時点のセンサー中心を pivot とする。
複数境界を越えて受付した場合は、該当する最後の補正まで合成済みの
snapshot を使用する。入力受付で固定する snapshot 自体は検出器固有の
読み出しを持たない。測定 covariance はセンサー軸と surface が一緒に
回転するので、対応する局所座標間の変換に基準姿勢を使う。

結果と実行スクリプトは `result/online_alignment_eicrecon_20261214/`。
既存の並進のみの A/B を4 worker で再実行し、8事象について静的結果と
照合した。ログは `verification-4workers.log`。
予定済み A/B/C を比較するスクリプトは `verify-rotation-updates.py`。

```sh
unset TESTBENCH_CONTAINER TESTBENCH_IMAGE TESTBENCH_PLATFORM
export MILLEPEDE_PREFIX=external/online_alignment_runtime_20261213_local/install
d=result/online_alignment_eicrecon_20261214
bash environment/run.sh python3 -B "$d/verify-rotation-updates.py" verification-rotation-new
```

4 worker の A/B/C 切替は `verification-rotation-updates/` に保存した。
sequence 0～2 は A、3～5 は B、6～7 は C。対応する固定 XML の ROOT、
hit、track、smoothed states、Mille 行と照合した。比較ログは
`verification-rotation-comparison.log`。Mille の局所微分では省略された
係数をゼロとして比較した。固定 XML で省略された3係数が動的経路では
約 -1.2e-33 だった。大域ラベルには同じ照合条件を維持した。
A 固定 ROOT は前回の A と一致し、CTest は7件通過した。

## 段階BのCollectorチェックポイント

Collector の連続・非再利用セッションでは、`--expected-batches 0` と
`--preserve-incomplete-at-eos true` を組み合わせると、EOS 時の端数を
公式 Mille reader で検証・確定する。ファイル名に `.incomplete` を含め、
専用 report に `pede_eligible: false` を記録する。端数には完全 batch
の completion marker を発行しない。従来の厳密な EOS 検証は既定値。

`TelescopeMilleContinuous1000Test` は合成の2,001 records を実 Mille writer
と ZeroMQ で処理した。最初の1,000件が EOS 前に確定し、次の1,000件が
別ファイルへ続き、両ファイルは直接書いたバイナリと一致した。末尾1件の
別保存も確認した。固定イメージの全 CTest 8件が通過。
結果は `stage-b-ctest.log`。この試験の Collector セッションは単一
geometry ID。補正版別の分離、再構成と並行した Pede、独立入力での候補
検証、受理した候補の自動適用は未接続。

### 補正版別のMille出力

`TelescopeMille:outputMode=versioned-file` は補正版の付いた事象を要求する。
`TelescopeMille:output` に新規ディレクトリを指定する。既定の完全 batch
サイズは1000 accepted tracks。補正版が変わった場合や EOS で残った短い
ファイルは `.incomplete` に確定する。遅延 worker の旧版事象も、新版に
混ぜず旧版の別ファイルへ格納する。完全 batch は公式 Mille reader で件数を
再確認し、書き込み終了後に completion receipt を公開する。
この receipt の `pede_eligible` は件数による区分で、候補の品質や
適用可能な parent version を判定するものではない。

保存済み SVT シミュレーション8事象を batch サイズ2で再生した。
1 worker と4 worker の両方で、version 0/1/2 の完全 batch が各1件、
端数が計2件だった。全レコードを監査の受付 sequence と照合し、ROOT の
Channel payload と再構成監査は従来の A/B/C 試験と一致した。
4 worker 側では、先に完了した新版事象の後で完了した旧版事象も
別の旧版端数ファイルに残った。固定環境の CTest 全8件が通過した。
ログは `verification-versioned-mille-compare-1.log`、
`verification-versioned-mille-pass-4.log` と `stage-b-versioned-ctest.log`。

```sh
unset TESTBENCH_CONTAINER TESTBENCH_IMAGE TESTBENCH_PLATFORM
export MILLEPEDE_PREFIX=external/online_alignment_runtime_20261213_local/install
d=result/online_alignment_eicrecon_20261214
bash environment/run.sh python3 -B "$d/verify-versioned-mille.py" verification-versioned-new 4
```

Pede の非同期起動、独立事象を使う候補検証、古い結果の照合と
後続事象への自動適用は未接続。MOSAIX 実入力は未検証。

### 独立した補正版別 writer と Pede worker

versioned-file モードは、有効または処理中の snapshot ごとに独立した
writer を持つ。同じ補正版の遅延事象は元の batch に加わる。完全 batch は
指定件数（既定1000 accepted tracks）で確定する。端数は最後の snapshot
参照が消えた後の処理時、または終了時に確定する。

Mille の `report` と追跡の `TelescopeAudit:output` は終了時の件数サマリー
を保持する。詳細はそれぞれのパスに `.events.ndjson` を足したファイルへ
事象ごとに追記する。versioned-file では tracking 側も既定で journal を
使用する。従来の集約 JSON は既存の出力モードで利用できる。

以下の worker は EICrecon と別のターミナルで実行する。batch ディレクトリ
ができる前から待機できる。

```sh
unset TESTBENCH_CONTAINER TESTBENCH_IMAGE TESTBENCH_PLATFORM
export MILLEPEDE_PREFIX=external/online_alignment_runtime_20261213_local/install
bash environment/run.sh python3 -B -m calibration.alignment.versioned_pede \
  --batches RUN/batches --jobs RUN/pede-jobs --build BUILD --config ALIGNMENT.json
```

完全 receipt のみを処理し、既定1000件とラベル・設計行列を照合する。
job ディレクトリを排他的に確保することで同じ receipt の再実行を防ぐ。
Pede は確定ファイルの作業コピーを使う。実行 PID、コマンド、終了状態と
fit または失敗の記録を job に残す。実 Pede の fit は同じ batch の独立な
数値計算と比較する。holdout の物理検証と適用はまだ接続していない。

再現スクリプトは `result/online_alignment_eicrecon_20261214/verify-live-pede.py`。
初回の保存 SVT 試験は4 worker、63事象、試験 batch サイズ8で実行した。
EICrecon PID 42 が稼働中に別 worker が Pede を起動し、完全7 batch の fit、
末尾7件の保存、ROOT 全63 entries と Channel の一致を確認した。
`verification-live-pede.log` と同名の結果ディレクトリに記録した。

最終コードでも63事象の4 worker 再生で、試験サイズ8の完全7 batch が
fit を返し、ROOT と Mille の事象照合が通った。試験サイズ2では Pede の
必要エントリ数を満たさず31 job が失敗した。EICrecon PID 42 は処理を
継続し、63 ROOT entries と全63 Mille records を受け取った。
設定の既定サイズ1000は Collector の合成2,001件テストで別途確認した。
ログは `verification-live-pede-final.log`、`verification-live-pede-failure.log`、
`stage-b-open-versions-ctest.log`（8件通過）。

### 独立事象による検証と実行中の適用

`TelescopeStreaming` の `telescope_zmq_source:alignment_mailbox` に新規の
run 専用ディレクトリを指定し、`telescope_zmq_source:run_id` と
`TelescopeTracking:eventAlignment=true` を設定する。既知補正の起動プラン
との併用は不可。EICrecon は補正版0で開始し、`active.json` を公開する。
Pede worker は前節の起動引数に以下を追加する。

```sh
--mailbox RUN/mailbox --geometry INITIAL.xml --holdout UNSEEN_CHANNELS.root
```

`--geometry` と `--config` は EICrecon の開始時の XML とラベル設定に
合わせる。今回の独立再構成 adapter は SVT の単層 Global Y、mm を扱う。
設定の既定 batch サイズは1000 accepted tracks。
`--relaxation` は試す変位を Pede 推定値の何倍とするかを指定する。
既定は1。run 専用ディレクトリは、EICrecon と検証 worker が共有する。

候補ごとに学習 batch と holdout の run/event が重複しないことを確認する。
物理 geometry audit 後、同じ holdout を XML 前後で実再構成し、入力
identity と Channel の一致を照合する。共通の accepted tracks の
smoothed residual RMS と平均 χ² がともに低下し、基準で accepted だった
事象がすべて accepted の場合に限って候補を公開する。効率は全入力事象に
占める accepted の割合。比較値は `holdout-comparison.json` に記録する。

入力受付側は現在版に対応する候補ファイルだけを読み、run ID・親版・
sensor transform を照合する。受理した候補はその時点の新規 sequence
から割り当てる。使用済み親版の候補は再適用されない。worker も現在版より
古い完全 batch、および候補を公開済みの親版の batch を Pede 起動前に
省く。検証不合格では候補を公開せず、現在版で処理を継続する。
mailbox と snapshot は検出器固有のラベル規則を持たない。

固定環境での実 SVT 検証は `verification-holdout-relaxed/`。
同じ保存入力の先頭24事象をオンライン用、末尾15事象を holdout 用に
分けた。4 worker、試験 batch サイズ8、緩和係数0.5。コンテナ内の同一
EICrecon PID 45 で、sequence 8 と16から版1、版2を自動適用した。
短い再生で EOS が検証に先行しないよう、試験 sender は batch ごとの
判定を待った。オンライン ROOT の24事象と Channel payload を照合した。

| 比較 | 平均χ² 前→後 | residual RMS 前→後 | tracking 効率 |
| --- | --- | --- | --- |
| 版0→1 | 55.0414 → 20.6823 | 23.461 → 14.381 µm | 15/15 → 15/15 |
| 版1→2 | 20.6823 → 12.5726 | 14.381 → 11.213 µm | 15/15 → 15/15 |

各更新で同じ独立15事象を再構成した。版2生成後にも候補の計算・検証は
行ったが、その候補を割り当てる入力は EOS 前に残っていなかった。
緩和係数1の別 run は版1まで進み、その後の5候補を棄却して48事象を
同じ版のまま処理した。旧版 receipt の Pede 未起動と、学習事象の
重複する holdout で候補を公開しないことも確認した。
全 CTest 8件通過。関連ログは同じ結果ディレクトリの
`verification-holdout-relaxed.log`、`verification-holdout-paced.log`、
`verification-holdout-refusals-copy/results.log`、`stage-b-mailbox-ctest.log`。

```sh
unset TESTBENCH_CONTAINER TESTBENCH_IMAGE TESTBENCH_PLATFORM
export MILLEPEDE_PREFIX=external/online_alignment_runtime_20261213_local/install
d=result/online_alignment_eicrecon_20261214
bash environment/run.sh python3 -B "$d/verify-holdout-auto.py" verification-holdout-new 8 0.5 24
```

実SVTでの連続適用試験は8件設定。1000件は既定値で、合成入力の
Collector ロールオーバー試験で確認した。実測 SVT、MOSAIX adapter と
物理検証、1000件での自動適用の性能測定は未実施。

## 段階Bの連続入力試験

live mailbox の有効版、versioned Mille receipt、検証済み候補に、EICrecon
起動時に実際に指定した単一 compact XML と alignment JSON の SHA-256
を記録する。worker は自身の入力ファイルをハッシュし、現在状態と
Mille receipt に照合してから Pede を開始する。受付側でも候補の
ハッシュ、run ID、親版を照合する。固定コンテナ内の標準 DD4hep include
を使った試験。compact XML が参照する任意の外部ファイルの推移的な
ハッシュはこの契約に含まれない。

| 自由度 | 既存の対応 | 自動検証・適用 |
| --- | --- | --- |
| SVT 単層 Global Y | Native Mille の label、固定 XML、動的 snapshot | 独立 ROOT を再構成して判定できる |
| 既知の回転 | Global X 回転を含む予定更新を4 workerで検証 | Pede の回転解を扱う holdout adapter は未実装 |
| 複数層 | 既存のオフライン補正モードと、複数センサーの snapshot 格納・候補形式 | 複数層 Pede 解の自動検証と適用は未実証 |
| MOSAIX | mailbox、worker、snapshot、補正版別 writer の共通設計 | MOSAIX の profile、実データと物理検証は未実証 |

新規 npsim 12,000事象を実 digitization と RawHit だけの多重度条件で
投影し、連続送信用11,415事象と独立 holdout 100事象を分けた。
`result/online_alignment_continuous_20261215/generate.py` に生成手順、
`verify-continuous.py` に連続試験と事象照合がある。
通常の `TelescopeZmqSender --root` を使い、batch 境界で sender を
待機させる試験用ロジックを外した。初回は ACK timeout 30秒が
繰り返し発生したため試験を停止し、通常 sender の ACK timeout 設定を
250 ms に変更して、新規出力先で再試験した。

```sh
unset TESTBENCH_CONTAINER TESTBENCH_IMAGE TESTBENCH_PLATFORM
export MILLEPEDE_PREFIX=external/online_alignment_runtime_20261213_local/install
d=result/online_alignment_continuous_20261215
bash environment/run.sh python3 -B "$d/verify-continuous.py" verification-new
```

### 連続試験の実測結果

`verification-250ms/` の単一 EICrecon PID 34、4 worker、既定1000
accepted tracks、緩和係数0.5。11,415入力とROOT 11,415 entriesの
identity・Channel payload が一致した。11,408 accepted tracks の
Mille records を、受付 sequence と補正版で突合した。入力と正式出力の
欠落・重複、および同じ Mille ファイル内の版混在は0件。
完全 batch は9件。3候補を検証・適用し、4件の不要 batch は計算を省き、
2件は Pede と独立数値計算の不一致で適用しなかった。

| 適用版 | 受付開始 sequence | Pede | 独立検証 | 公開から適用 | fit開始から適用 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 | 3840 | 0.708 s | 12.495 s | 0.129 s | 13.484 s |
| 2 | 6950 | 0.765 s | 10.371 s | 0.248 s | 11.563 s |
| 3 | 10420 | 0.608 s | 9.270 s | 0.017 s | 10.060 s |

100 holdout 事象の tracking 効率は全版で100/100。残差 RMS は
23.797 → 15.205 → 11.994 → 11.056 µm、平均χ²は
56.629 → 23.120 → 14.386 → 12.224。
送信開始から EICrecon 終了まで65.52 s、174.2事象/s。Linux の
`/proc` からサンプルしたピークは EICrecon 450.8 MiB、Pede worker
1101.1 MiB。後者は worker 本体とその子プロセスを合算した値ではない。

0.25秒間隔のサンプルでは、各 Pede プロセス実行区間に再構成監査と
Mille 出力が増加した。短い Pede 区間では ROOT ファイルのサイズ増加は
観測しなかった。100事象の独立検証中は、各区間で新規受付1,300～1,900
件と ROOT・監査・Mille のファイル増加を確認した。時刻とサイズは
`monitor.ndjson`、集計は `timing.json` と `summary.json`。
sender は ACK を213回再試行した。最終の identity 照合では重複はなかった。

identity の異なる候補を source が拒否し、Geometry・alignment 設定を
それぞれ変更した試験では worker が Pede 起動前に拒否した。
`verification-identity-mismatch/results.log` を参照。
全 CTest 8件通過。ROOT は `verification-250ms/reco.root`。

## 回転・複数層と保存入力の再処理

SVT holdout adapter は、登録済み回転・複数層 profile で既存の XML 補正、
幾何・包含・姿勢検証を使う。候補と親 XML を ACTS で読み戻した姿勢の差を
Global の並進と回転ベクトルとして公開する。単層 Global Y の既存経路を
維持した。MOSAIX 向けの独立再構成 adapter は未実装。

ビーム頂点幅を設定した別の実 SVT シミュレーションを使い、各 profile で
4 worker、オンライン入力240事象、独立 holdout 100事象、試験 batch
サイズ120、緩和係数0.5で検証した。試験 sender は batch 境界で検証完了を
待った。両 run で同一 EICrecon 内の sequence 120 から版1を適用した。

| profile | 適用値 | holdout 残差 RMS | holdout 平均χ² | 効率 |
| --- | --- | --- | --- | --- |
| L1 Global Rx | +3.6042 mrad | 15.431 → 13.875 µm | 23.812 → 19.253 | 100/100 → 100/100 |
| L1/L2 Global Y | +39.127 / −30.683 µm | 32.478 → 19.665 µm | 105.485 → 38.671 | 100/100 → 100/100 |

結果と再試験スクリプトは `result/online_alignment_extended_20261215/`。
上記以外の複合 profile、回転・複数層での1000件連続自動適用の性能、
MOSAIX 実入力は未検証。

保存された Channel ROOT の半開区間を別プロセスで再構成する。

```sh
export MILLEPEDE_PREFIX=external/online_alignment_runtime_20261213_local/install
d=result/online_alignment_continuous_20261215
bash environment/run.sh python3 -B -m calibration.reconstruction.replay \
  --source "$d/channels.root" --first 900 --stop 4150 --version 1 \
  --geometry "$d/verification-250ms/mailbox/geometry-1.xml" \
  --build "$d/build" --output "$d/replay-v1-new"
```

新しい適用 receipt があれば `--geometry` の代わりに `--mailbox` で
適用済み版と XML SHA-256 を照合できる。入力範囲は保存 ROOT の entry
位置。オンラインの適用境界と再処理の物理的な対象区間は独立であり、
後者は利用者が指定する。再処理ではオンラインへの送信も Mille 生成も
行わない。

連続試験の版1で entry `[900,4150)` を再処理した。fit に使った1,000
事象すべてと計算・検証中の事象、sequence 3840 以降を含む。
出力 `replay-v1/reconstruction/reco.root` は3,250 entries、3,248
accepted tracks。入力 identity と Channel payload は同一区間と一致。
オンラインROOTは保持した。範囲と SHA-256 は `replay-v1/replay.json`。

### Pede 不一致と ACK 再試行

連続試験の不一致2件は、Pede が局所χ²の大きい1レコードずつを棄却し、
独立計算は全1,000件を使っていたため。独立計算から最大局所χ²の事象
985/7666（受付 sequence）をそれぞれ除くと、Pede の印字精度内で一致した。
全件との不一致時に候補を棄却する既存条件は維持した。
`pede-rejections.log` に数値を記録した。

213回は送信側のACK受信 timeout による同一sequenceの再送。
再構成を外した600件対照は IPC/TCP とも0回。再構成付き320件は既定の
受信上限10で IPC 4回・TCP 2回、上限512の IPC では0回だった。
受信上限はアプリケーションFIFOとZeroMQの双方に効くため、この試験で
両者の寄与は分離していない。元の213回の個別原因を示す履歴はない。
対照ログは `ack-probe.log` と `ack-trace-*/sender.log`。
transport の既定設定と再送検証は変更しなかった。CTest 8件通過。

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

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

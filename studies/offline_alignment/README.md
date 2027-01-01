# MOSAIX Alignment を保存データから評価する

## 最初に試す手順

リポジトリのルートから実行する。入力には `bash run.sh --debug` で保存した capture ディレクトリ、または下記の構成で準備した入力一式を使う。通常運転では処理済み MXTF を順次解放する。保存済み履歴の表示には通常版の完了した capture も使える。入力と出力は Git 管理外に置く。

Python 3.10 以降と NumPy を使う。ROOT ファイルを作るには uproot 5.6.9 以降も必要。環境を分ける場合は `STUDY_PY` と `PLOT_PY` にそれぞれの Python のパスを指定する。どちらも省略した場合は `MOSAIX_PYTHON` または `python3` を使う。

```bash
export INPUT_DIR=/absolute/path/to/capture
bash studies/offline_alignment/offline.sh history
bash studies/offline_alignment/offline.sh plan --tracks 100 --set-index 0
bash studies/offline_alignment/offline.sh fit --sizes 50 100 500 1000 --repeats 5
```

`INPUT_DIR` の既定値は `input/offline_alignment`。出力は `result/offline_alignment` に実行別に保存し、`RESULT_DIR` で変更できる。通常運転の設定や Geometry は書き換えない。以下の本数や k は Run 93 の評価例であり、別の Run では異なる。

`history` は過去に行った外部周回の記録をROOTに書き出す。`fit` はそのうち Set 0 の最終 Geometry（k=10）で新たに抽出・計算する。この2つはDocker不要。毎回 `OUTPUT` の後に表示されたフォルダに `analysis.root` ができる。既存の結果は残る。

初回に確認した `fit` の表示は `verified N=2048, rank=17, NDF=15924`。4条件に5抽出ずつで20点になる。CSVには全件検算の `rep=-1` を加えた21行が入る。`Pede traces` が0なのはこのモードの通常動作。

## モードごとに変わるもの

| コマンド | 入力 | 何を計算するか | 送信処理 |
|---|---|---|---|
| history | 保存済みの各 Set の校正記録 | 過去の外部周回 k ごとの ACTS 平均 χ² と採用本数 | なし |
| fit | 保存済み Track と Mille 測定記録 | 固定 Geometry で X, Y, Z, Rx の線形解・不確かさ・検証 | なし |
| pede | fit と同じ | 同じ4軸の処理に本物の Pede を加え、内部周回 j を記録 | なし |
| plan | 保存済み MXTF と取得記録 | Set の区間と入力の整合性だけを確認 | なし |
| loop | plan で選んだ区間 | 同一の MXTF を Geometry ごとに再Trackingし、Pedeで補正と収束判定 | コンテナ内の IPC |
| compare | 既存の CSV や timing.json | 指定した結果を1個の ROOT ファイルに再集計 | なし |

`pede` と `loop` だけが Linux/amd64 の EIC Docker を使う。リポジトリ、入力、評価コードを読み取り専用、今回の出力だけを書き込み可能にして起動する。ネットワークは `--network none`。`loop` では EICrecon の既存入力に合わせて MosaixMxtfSender が保存データを ZeroMQ の `ipc://` で渡す。別のPCや外部ポートは不要。最後に検証用のイベント情報をファイルに残すことはあるが、Webサーバーは起動しない。

## 1　MillePede の内部周回だけを見る

Docker Desktop が起動していて、開発用の固定イメージが手元にある状態で実行する。

```bash
bash studies/offline_alignment/offline.sh pede --sizes 50 100 500 1000 --repeats 5 --pede-iterations 3
```

- `--sizes` はフィットに渡す実本数 N。ランダムに親 TF を並べ、同じ親 TF 内の Track を分割せずに N 本を選ぶ。Set 0 の2,048本を母集団にする。
- `--repeats` は抽出の繰り返し回数。既定の seed は93。抽出間で Track が重複するため、独立試行ではない。
- `--pede-iterations` は Pede の method inversion に渡す設定値。既定値3なら統合版と同じ。実際に到達した j は `probe.csv` の `trace` 列で確認する。j=0 は初期評価。`fc` は目的関数の評価回数。品質条件で Pede の前に止まるケースもある。
- Geometry と Track を固定しているため、保存済み ACTS χ² は Pede 内で変化しない。内部の変化には `fcn_value` と同じ呼び出しの初期値に対する比を用いる。`chi2_before` と `chi2_after` は直接解による線形診断で、内部反復履歴は `trace` に分離している。
- 全件の検算も1回行う。`stage_ms` は4軸処理と検証の時間で、実 Pede を呼んだときはその時間も含む。`pede_s` は Pede プロセスのみ。

## 2　EICrecon で再Trackingして外部周回を見る

まず Docker 不要の区間確認を行う。

```bash
bash studies/offline_alignment/offline.sh plan --tracks 100 --set-index 0
```

この Run 93 では `source_selected=613`、`complete_sets=6`、`first_tf=0`、`last_tf=15915`。`tf_start_span_s=9.5496` は最初と最後の TF 開始時刻の差。処理にかかった秒数とは区別する。次に Docker を使って1 Set だけ実行する。

```bash
bash studies/offline_alignment/offline.sh loop --tracks 100 --set-index 0 --iterations 12 --pede-iterations 3
```

1. 取得時の選別で100本に達した親 TF までを選ぶ。親 TF の境界を保つため、一般には指定本数を少し超えることもある。
2. v0 を使い、同じ区間を EICrecon と ACTS で再構成する。最初の評価を k=0 とする。
3. 採用 Track から Mille の測定記録を作り、統合版の `set_fit.fit_set` を実行する。4軸が安定すると6軸も評価し得る。1つの k に Pede 呼び出しが複数ある場合、j は各呼び出しで0に戻る。
4. `update` の場合は試験内の Geometry を更新し、同じ区間を再Trackingする。`--iterations 12` は最大12評価（k=0〜11）。早く終了することがある。最後の PODIO 出力と検証用の再構成は別扱い。
5. `trial/timing.json` で `status`、`reason`、`stable_axes`、`steps`、`worker_s` を確認する。`STABLE` 以外は成功扱いにしない。`worker_s` は区間抽出から最終出力まで。データ取得、入力区間の探索、待ち行列、コンテナ起動、評価用グラフ作成を除く。`fit_s` には Pede 時間を含むため二重に足さない。

過去の Set 0 では同じ区間が k=0 で100本、k=5 で843本、k=10 で2,048本になった。平均 ACTS χ² も採用母集団とともに変わる。取得時の合計613本では `--tracks 1000` は成立しない。`--sizes 1000` は最終状態から抽出するので成立する。この試験だけで初期 Alignment に必要な最小本数は決められない。

## 3　結果を見比べる

`loop` の内部上限を変えるには同じ Set で前節を再実行し、例えば `--pede-iterations 5` を指定する。条件を揃えた複数の実行が終わった後、次のコマンドでまとめる。対象のフォルダに失敗した試行がある場合は `timing.json` を確認し、必要に応じて対象を明示する。

```bash
bash studies/offline_alignment/offline.sh compare --timed result/offline_alignment/loop.*/trial --at-outer 2 --at-inner 1
```

`--at-outer` と `--at-inner` は集計で取り出す k、j の指定。指定した周回まで到達しなかったデータは補間しない。時間比較には入力、初期値、判定条件、収束軸が揃った STABLE のみを使う。成功率も別に確認する。Pede 単独、線形診断、1 Set の総時間はそれぞれ別の量。

| ROOT 内の場所 | 主な中身 |
|---|---|
| P1_iteration | history は過去の外部履歴、pede は内部履歴、loop は両方 |
| P2_statistics | fit と pede は実フィット本数 N、loop は取得区切りの本数 |
| P3_time | fit は4軸診断、pede は4軸と Pede 単体、loop は収束した Set の総時間 |
| data | TTree。外部履歴は outer、抽出結果は fixed_draws、時間の詳細は trial_clock 等 |

`fit` は周回を動かさないので P1 は空。`history` は P1 のみ。`compare` で保存履歴と今回の抽出結果を1ファイルにまとめる例を示す。

```bash
bash studies/offline_alignment/offline.sh compare --capture "$INPUT_DIR/capture" --fixed result/offline_alignment/fit.*/probe.csv
```

ROOT を起動できる環境なら、まとめた `analysis.root` のあるディレクトリから ROOT プロンプトで以下を実行する。`ALP` は軸、折れ線、点を描く。

```cpp
auto f = TFile::Open("analysis.root");
f->Get<TGraph>("P1_iteration/run00_set00_mean_chi2")->Draw("ALP");
f->Get<TTree>("data/outer")->Scan("outer:tracks:mean_chi2", "set_id==0");
f->Get<TGraph>("P2_statistics/probe00_set00_mean_chi2_median")->Draw("ALP");
f->Get<TGraph>("P3_time/probe00_set00_ms_median")->Draw("ALP");
```

## 評価コードと開発コードの関係

このディレクトリの `offline.sh` は同じチェックアウトの再構成、区間分割、校正処理を参照する。オンライン取得プロセスからの呼び出しはない。固定診断の対象は最終結果が X/Y/Z/Rx の4軸で安定した Set。6軸の最終フィットには同じ4軸診断を適用しない。再 Tracking の `loop` は本体と同じ段階選択を使う。

| 読む順番 | 担当 |
|---|---|
| fixed_scan.py の analyse と one_stage | fit_scan.py で照合、抽出後に開発側の calibration/alignment/set_fit.py の _stage を呼ぶ |
| timed_replay.py の select と trial | 開発側の calibration/alignment/set_intervals.py で区間を決め、calibration/alignment/set_runner.py の Coordinator.worker と iterate を利用 |
| calibration/reconstruction/set_replay.py の replay | Geometry を反映し、同じディレクトリの mosaix.py の reconstruct から EICrecon を起動 |
| calibration/alignment/set_fit.py の fit_set | 品質判定と4軸・6軸の段階選択。versioned_pede.py の run_pede が外部ソルバーを起動 |
| pede_trace.py と make_plots.py | 内部ログを解析し、数値・TGraph・TTree を保存して読み戻す |

`loop` は実際の関数の前後に計時とログの読み取りを挟む。内部上限の変更は試験プロセスだけに適用する。通常運転の複数 Set の並列処理や、前 Set の校正値の自動継承は再現しない。独立に1 Setずつ初期値から比較する。オンライン側へ Geometry を配布しない。

## 入力と再現条件

- 完了した capture の `configured.json` から Run を解決する。固定診断の既定は Set 0 の `set_alignment/debug/set-000000/final`。設定時に Track Set を有効にし、`--debug` で保存する。通常の圧縮済み結果だけから MXTF や Mille を復元することはできない。
- `plan` と `loop` は取得時の manifest に従って `received/wire/` の分割ファイル、または旧形式の `builder/wire.jsonl` を読む。直接 MXTF 入力では絶対時刻を補わず `tf_start_span_s` は null となる。分割の幅は保存容量の上限ではない。
- 取得、固定診断の最終 Track、校正履歴が別々の場所にある場合は、次の例で必要な記録を新しいフォルダに複製する。`run/` に取得記録、`final/` に最終 Track と Mille、`capture/` に校正履歴を置く。同じ区間と Geometry の記録を選ぶ。固定診断時に関連する情報と採用 Track を照合する。
- `pede` と `loop` は [環境構築手順](../../docs/MOSAIX_TESTBEAM.md) で構築した固定 EIC イメージと Pede が必要。`loop` は同じ版の `build/step1` と `result/libalgorithms_tracking.so` も必要。コンテナの外への送信や Geometry の配布は行わない。

```bash
mkdir -p input
python3 -B studies/offline_alignment/prepare_input.py \
  --run /path/to/acquisition/runs/run-ID \
  --final /path/to/set-000000/final \
  --capture /path/to/completed-capture \
  --output input/offline_alignment
export INPUT_DIR="$PWD/input/offline_alignment"
```

既存の入力一式がある場合はそのディレクトリを `INPUT_DIR` に指定する。再作成は不要。新しい試験で使用する入力の準備方法は [Run ガイド](../../docs/MOSAIX_RUN.md) を参照。

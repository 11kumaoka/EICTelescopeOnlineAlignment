# Plane 06 を挿入した MOSAIX の 6 層運転

[実験用 PC の更新、実測 MXCR の入力設定と個別起動手順](MOSAIX_PLANE06_REPLAY.md)

**実運転前に Plane 06 の X 座標を測定すること。375 mm はシミュレーション専用。**
ビーム軸は +X。既設機器の位置は従来の公称値を引き継ぐ。

|ビーム順の Layer|DAQ Plane|公称 X (mm)|Alignment の両端固定設定|
|---|---|---:|---|
|0|00|250|固定|
|1|01|300|補正|
|2|02|350|補正|
|3|06|要測定|補正|
|4|03|400|補正|
|5|04|450|固定|
|読出しなし|05|500|対象外|

DD4hep 内の追加のモジュール ID 6 は下流の P05 の非感応シリコン 12 枚を表す。
P06 の読出しは L3。ACTS の感応面は 6 × 12 枚。旧配置の補正定数をそのまま流用しない。

## 入力と設定

[統合版のセットアップとビルド](MOSAIX_TESTBEAM.md) を済ませ、リポジトリ直下で実行する。
実運転用には測定値を環境変数 PLANE06_X_MM に設定する。出力は新規ファイルを指定する。

~~~bash
mkdir -p result
python3 -B -m geometry.mosaix.planes --plane06-x-mm "${PLANE06_X_MM:?measured X in mm required}" --output result/plane06-measured.json
~~~

生成時に順序と隣接する Geometry の外形の重なりを検査する。次の設定を一組で保存する。

- Replayer と TempTF Builder に共通の JSON を渡す。トップレベルの
  `daq_planes` を `[0,1,2,6,3,4]`、`active_layers` を `[0,1,2,3,4,5]` とする。
  `sources` と `layers` の各行で `layer` の代わりに数値の `plane` を指定する。
  各配列に 00、01、02、06、03、04 を 1 回ずつ含める。P05 用のポートは不要。
  例えば P06 の両行に `"plane":6` と同じ endpoint を指定し、sources に実機の chip と file、
  layers にその機器の gta_to_logical_tile を設定する。実際の配線と GTA 順を照合する。
  下記試験の periodic4/planes.json と hit1/planes.json が完全な例。ポートや chip 名は試験用。
  旧 5 層用の 00/01 交換指定は併用しない。
- 入力時に物理順の L0〜5 に変換する。MXTF の mask は 63。CellID、同期、Unfolder、
  Tracking、Alignment、ROOT の添字はすべて Layer。MXTF に DAQ ID は含まれないため、
  外部 Sender を使う際も送受双方の対応表を開始前に確認する。
- [Run Control](MOSAIX_RUN_CONTROL.md) の geometry.config に
  `/work/result/plane06-measured.json`、geometry.pose に nominal、active_layers に
  `[0,1,2,3,4,5]` を指定する。manifest.json と geometry.json で割当を確認する。
  Run Control は v0 固定で Mille を保存し、自動更新試験は下記の独立プロセスで行う。
- 従来配置は daq_planes を省き、既存の layer 指定を使用する。

## 固定 Docker での再現試験

以下の 375 mm 設定を実運転へ転用しない。新しい出力先で実行する。

~~~bash
set -e
r=result/plane06-trial
mkdir "$r"
driver=validation/run_mosaix_testbeam.sh
bash environment/run.sh python3 -B -m geometry.mosaix.planes --plane06-x-mm 375 --output "$r/test-only.json"
bash environment/run.sh bash "$driver" simulate "$r/sim" "$r/test-only.json"
bash environment/run.sh python3 -B -m validation.export_hit_planes "$r/sim/full/response" "$r/hit-planes"
bash environment/run.sh bash "$driver" run "$r/sim" "$r" periodic-trigger 4
bash environment/run.sh bash "$driver" run "$r/sim" "$r" hit-correlation 1
bash environment/run.sh python3 -B -m validation.mosaix_stream "$r/periodic4" "$r/hit1"
~~~

各 run は独立した Replayer、Builder と MXTF Sender、EICrecon、Pede と品質評価を起動する。
各出力先の builder/daq_planes.json、reconstructed.root、mailbox/v1.json を確認する。
Web は対応表が出力されてからホストで起動する。異なる配置はサーバーを分ける。

~~~bash
run=result/plane06-trial/periodic4
python3 -B visualization/mosaix/server.py --snapshots "$run/snapshots" --alignment-run "$run" --window-log "$run/builder/subtf-windows.jsonl"
~~~

表示された URL を開き、左から P00、P01、P02、P06、P03、P04 の順であることを確認する。
停止は Ctrl+C。Web の停止はデータ取得に影響しない。

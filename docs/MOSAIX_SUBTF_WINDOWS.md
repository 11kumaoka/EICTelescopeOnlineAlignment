# MOSAIX Sub-Timeframe Window Monitoring

## 起動

既存の [Monitoring](MOSAIX_HIT_MONITORING.md) で Snapshot を有効にする。
`mosaixReplayer.direct_mxcr_zmq` の MXTF 出力を使うと、
`--output-dir` に `subtf-windows.jsonl` を生成する。
Periodic Trigger は `--sync-mode periodic-trigger`、Hit-based は
`--sync-mode hit-correlation`。入力のレイヤー割当は従来どおり設定する。

同一 Run の Snapshot と Builder ログを明示して起動する。下の例では
`run` の下に snapshots と builder がある。Docker 内で作ったファイルを
ホストから参照する場合は、ホスト側のパスを使う。

```sh
bash visualization/mosaix/prepare.sh
run=result/subtf/snap/hit5
python3 visualization/mosaix/server.py --snapshots "$run/snapshots" \
  --window-log "$run/builder/subtf-windows.jsonl" --port 8080
```

[Data quality](http://127.0.0.1:8080/) タブの既存プロットの下に表示される。

* **Window Count Distribution** は全記録を対象に、層別に Window 数ごとの TF 件数を表示する。
* **Window Count History** は直近 512 件の TF ID と各層の Window 数を表示する。
  カーソルを合わせて数値を読み、層ごとのボタンで表示を切り替える。
  同じ値が重なる場合も座標をずらさない。凡例の数値は最新 TF の値。
* **Inactive** は入力マスクで除外した層。**0** は有効な層で境界が同じ場合。
  **Unknown** は層の境界が未取得・不正な場合。分布に含めず、時系列に空きを残す。
  例えばゼロ抑制で DATA がなくても境界が 12 Window 離れていれば 12 と数える。

## 区間と品質

`N_window = window_end - window_begin`。両方式とも半開区間で、
ヒットの有無、Window ID の種類数、DATA パケット数は計算に使わない。

| 方式 | 境界 | 同期・品質情報 |
| --- | --- | --- |
| Periodic Trigger | DirectTFBuilder が展開した層別の window_begin / window_end。16 bit 折り返し後も絶対値の差を取る | trigger_ids、publication の reason と pending_layers、occupancy、has_late_data、層ごとの issues |
| Hit-based | FixedTFBuilder の各 Coverage.begin / end。同期補正後の各層の観測区間と固定 TF の共通部分。負の座標も有効 | calibration_id、partial、各層の missing_pairs と suppressed_or_unknown_pairs |

Hit-based の品質カウンターは (Window, GTA) のペア数であり、Window 数から差し引かない。
先頭・末尾の部分 TF では同じ TF でも層ごとに値が異なる。
未確定の境界から TF 自体が作られなかった場合は、架空の TF を記録しない。

## 保存範囲と制約

* 1 TF 1 行の `mosaix-subtf-windows-v1`。run_id、run_number、timeframe_id、
  active_layer_mask、mode、sync、layers を持つ。layers の各要素は
  layer_id、window_begin、window_end、n_window、quality を持つ。
* 計測位置は Builder が MXTF Sender の標準入力へ書き込んだ直後。
  Sender の ACK や EICrecon の処理完了を示す記録ではない。
  ROOT の Snapshot と Builder の最新 TF は更新タイミングが異なる。
  MXTF の仕様、Hit の投影、ACK、ROOT 内の既存ヒストグラムは変更しない。
* ブラウザは Snapshot の Run ID、単一の Run Number、Active Layer Mask を照合する。
  ログ未指定、欠損、Run 不一致、重複 TF、破損の場合は Unknown とし、
  既存 ROOT 表示は引き続き利用できる。同じ Run ID と番号の使い回しは識別できないため、
  実行ごとに固有の Run ID と新規出力先を使う。
* ログは追記形式で自動削除しない。試験時の 6 層 Hit-based で約 1 kB/TF。
  書き込み失敗時は標準エラーに警告して記録を止める。監視側は完全な行のみ差分集計し、
  ログが途絶えた場合は最後に記録された TF までを表示する。再起動時は先頭から集計する。
  全期間の個別区間は元の JSONL から参照できる。

## 試験

既存の MXTF Sender、TelescopeStreaming、MosaixSplitting、MosaixMonitoring を
含むビルドを指定し、未使用の出力先を使う。ブラウザ試験は Node.js、Playwright、Chrome を使用する。

```sh
bash environment/run.sh python3 -B -m unittest -v mosaixReplayer.tests.test_subtf_windows
bash environment/run.sh python3 -B -m validation.check_subtf_windows \
  --build result/build --output result/subtf/snap
node validation/check_subtf_dashboard.cjs result/subtf/snap result/subtf/browser
```

## 今後の改善項目

Window Count History の表示期間拡張は今後の改善項目とする。

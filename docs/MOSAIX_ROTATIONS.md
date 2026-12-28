# MOSAIX Layer回転の設定と検証

## 運用範囲

この2 GeVシミュレーションでは **Y/Z/Rxの12自由度を評価用に推奨する**。既定値は従来の8自由度。Ry/Rzは統計誤差と既知の注入量からのずれが大きく、20自由度解をそのまま自動適用しない。実ビーム運用の承認は今回の対象外。

`-PMosaixSplitting:alignmentConfig=/work/calibration/alignment/config/mosaix_yzrx.json` で選択する。
Milleとソースで同じ設定を読み、バッチのidentityに設定ファイルのハッシュとモードを結び付ける。Pedeは各receiptから対象パラメータを決定する。

| ファイル | 各Layerの自由度 | 自動承認の対象 |
|---|---|---|
| mosaix_yz.json | Y, Z | 対象 |
| mosaix_yzrx.json | Y, Z, Rx | 対象 |
| mosaix_full.json | Y, Z, Rx, Ry, Rz | 対象外 |
| mosaix_Rx.json, mosaix_Ry.json, mosaix_Rz.json | 指定した1軸 | 対象外 |

L0/L5を固定し、L1–4のラベルは800000 + 100 × Layer + 軸番号。番号2,3をY,Z（mm）、4,5,6をRx,Ry,Rz（rad）とする。この従来のモデルではX並進を固定する。[実測の全軸モデル](MOSAIX_MEASURED_ONLINE.md) は番号1をX並進に使い、固定層なしでも計算できる。現行の対称6×2配置では12面の中心の平均がLayer中心に一致する。重心が原点からずれた任意のtile_posesは未対応。

現在の中心をp、Tile位置をc、姿勢をR、Global回転ベクトルの指数写像をQ、並進をtとすると、補正後は
`c' = p + Q(c − p) + t`、`R' = QR`。MilleではTile中心まわりの回転微分に、並進微分と `axis × (c − p)` の積を加える。Holdoutは基準compactからrotation_history_radを順に適用し、最後に累積Global並進を反映する。Rollbackは保存した絶対変換と履歴を復元する。

角度用に暫定設定した上限は1回6 mrad、収束判定の統計誤差0.1 mrad、残補正の信頼上限0.5 mrad。並進用の上限は従来どおり。既定のQualityはPede警告を拒否する。以下のシミュレーションの全フィットでPede status 1（bad measurements）が出ており、オンライン検証では既存のシミュレーション専用許可を使用した。

## 再現手順

基点06963e0、environment/run.shの固定amd64イメージ67c914295a92。ビルドと依存関係は [Mille手順](MOSAIX_MILLE.md)、独立検証用入力の準備は [Lifecycle手順](MOSAIX_LIFECYCLE.md) を参照。今回の実行ではbeamtest作業ツリーのexternal/current、パッチ済みproviderと凍結入力をコピーした。training.jsonlのSHA256は411aa5aba337d15a73ea91d6aa3c8753e0fb139481b00a02d42a45ab854d6d3a。

```bash
bash environment/run.sh python3 -B -m validation.check_mosaix_rotations --output result/scan --stream result/inputs/training.jsonl
bash environment/run.sh python3 -B -m validation.check_mosaix_rotations --output result/wide --stream result/inputs/training.jsonl --modes Rx yzrx full --angles 5 --frames 5000 --cut 500
bash environment/run.sh python3 -B -m validation.check_mosaix_lifecycle --mode convergence --rx-mrad 0.1 --output result/conv
bash environment/run.sh python3 -B -m validation.check_mosaix_lifecycle --mode rollback --rx-mrad 0.1 --output result/roll
```

出力先は毎回新しいディレクトリにする。各条件で同一入力を再生し、最初の完全な1,000 accepted tracksだけをフィットする。条件間の測定は相関する。各Versionの余りは繰り越さない。L1–4の回転は順に−,+,−,+。fullは3軸それぞれに表の角度を与えた。複合試験のY/Zは順に (2,−3), (−3,2), (4,−2), (−2,3) µm。

## 測定結果

100トラックの倍精度Milleバイナリから白色化を戻し、独立な直線と平面の交点の中心差分と比較した。最大絶対差はY/Zで5.84e−11、6.39e−11、Rx/Ry/Rzで9.40e−10、6.75e−10、7.51e−10 mm/rad。

表のλは局所4変数を除いた正規行列の最小・最大固有値。κはその2ノルム条件数で、mmとradの数値スケールに依存する。ρはデータのみの共分散から得た非対角相関の最大絶対値。各軸の数値は4層での最大絶対Closure（推定補正＋初期ずれ）と最大Pede統計誤差を順に示す。最大値を与える層が異なる場合がある。fit/result.json に全固有値、相関行列、データのみの誤差、各推定値と単位、親Versionを、closure.json に層ごとの残差とpullを記録する。回転を含むフィットのPede誤差は単位pre-sigmaを含む逆行列で照合した。8自由度は従来のデータのみの照合を維持した。

| モード | 角度 mrad | Rank | λ最小–最大 | κ | 最大ρ | Y µm | Z µm | Rx mrad | Ry mrad | Rz mrad |
|---|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|
| yz | 0 | 8 | 7.69e+06–2.77e+07 | 3.6 | 0.350 | 0.42 / 0.27 | 0.94 / 0.246 | — | — | — |
| Rx | 0.1 | 4 | 5.33e+08–1.6e+09 | 3 | 0.350 | — | — | 0.0822 / 0.0324 | — | — |
| Rx | 1 | 4 | 4.91e+08–1.47e+09 | 3 | 0.350 | — | — | 0.0909 / 0.0338 | — | — |
| Rx | 5 † | 4 | 5.36e+08–1.61e+09 | 3 | 0.350 | — | — | 0.0689 / 0.0323 | — | — |
| Ry | 0.1 | 4 | 519–1.54e+03 | 2.97 | 0.346 | — | — | — | 223 / 32.9 | — |
| Ry | 1 | 4 | 1.32e+03–2.23e+03 | 1.68 | 0.171 | — | — | — | 128 / 24.7 | — |
| Ry | 5 | 4 | 8.69e+03–2.29e+04 | 2.63 | 0.299 | — | — | — | 33.1 / 8.34 | — |
| Rz | 0.1 | 4 | 544–1.62e+03 | 2.97 | 0.347 | — | — | — | — | 35.8 / 32.2 |
| Rz | 1 | 4 | 1.21e+03–2.18e+03 | 1.79 | 0.178 | — | — | — | — | 27.9 / 25.2 |
| Rz | 5 | 4 | 7.55e+03–1.93e+04 | 2.56 | 0.288 | — | — | — | — | 3.9 / 9.02 |
| yzrx | 0.1 | 12 | 4.27e+06–1.59e+09 | 372 | 0.664 | 0.344 / 0.361 | 1.02 / 0.246 | 0.0917 / 0.0437 | — | — |
| yzrx | 1 | 12 | 3.91e+06–1.46e+09 | 373 | 0.697 | 0.581 / 0.376 | 1.41 / 0.249 | 0.181 / 0.0478 | — | — |
| yzrx | 5 † | 12 | 4.29e+06–1.62e+09 | 378 | 0.663 | 0.452 / 0.36 | 0.815 / 0.246 | 0.0887 / 0.0432 | — | — |
| full | 0.1 | 20 | 491–1.59e+09 | 3.23e+06 | 0.668 | 0.383 / 0.363 | 0.88 / 0.247 | 0.102 / 0.044 | 230 / 32.9 | 38.8 / 32.3 |
| full | 1 | 20 | 539–1.46e+09 | 2.7e+06 | 0.706 | 1.53 / 0.444 | 1.46 / 0.309 | 0.329 / 0.0578 | 207 / 32.5 | 35.1 / 27.8 |
| full | 5 † | 20 | 1.54e+03–1.62e+09 | 1.05e+06 | 0.937 | 4.64 / 0.751 | 5.19 / 0.695 | 0.886 / 0.123 | 177 / 23.3 | 23 / 9.04 |

† 標準のCKF χ²カット15、2,100 TFでは5 mrad時の採用数はRx単独8、yzrxとfull各3。統計不足のためPedeを実行しなかった。表の該当3行だけはカット500、5,000 TFの診断試験で、採用数は順に3,468、3,463、3,463。標準カットは変更していない。誤対応率と実ビームでの妥当性は未検証。

12自由度でも1 mradでは最大約6σのずれがある。20自由度はフルランクでもRy/Rzの感度が不足する。単一バッチの形式誤差から精度保証はできない。

## Online検証

12自由度、0.1 mradの独立Holdoutで共通1,401件の層平均残差RMSが2.384から0.266 µm、χ²/ndfが1.200から1.061に改善した。適用後の別サンプルでも改善を確認し、続く2バッチで収束した。故障試験ではv1適用後にL2のYに6 µmを追加し、v2の悪化を検出してv3でv1の全変換を復元した。

別の隔離シミュレーションで [手動承認経路](MOSAIX_MANUAL_ALIGNMENT.md) の承認操作をスクリプトで模擬し、TF 2400と4800で連続適用した。自動Qualityが2回承認した実験とは異なる。各試験で全Versionの72面の位置と姿勢をOffline Geometryと照合した。標準PODIO ROOT出力を維持した。

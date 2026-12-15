# SVT の連続 Online Alignment 最終検証

`35519bd` の実装を固定環境（[イメージと依存](ONLINE_ALIGNMENT_CHECKPOINT.md)）で検証した。
ビルドは `result/online_alignment_continuous_20261215/build`、Mille/Pede は
`external/online_alignment_runtime_20261213_local/install` を使用した。
npsim と TelescopeDigitization で作成した SVT シミュレーションから、
14,323事象を連続入力に、別の100事象を独立検証に使った。
各試験は通常の ACK sender を使用し、バッチ境界で送信を待機させず、
4 worker の EICrecon を EOS まで一つの PID（各コンテナ内で39）で運転した。
適用量は検証に合格した Pede 解の0.5倍。

| 補正 profile | 版1以降の入力受付 sequence | Accepted tracks | 1,000本の確定ファイル | 端数ファイル | 事象/s |
| --- | --- | ---: | ---: | ---: | ---: |
| L1 Global Rx | 3060, 8019, 12855 | 14,318 | 12 | 4 | 162.9 |
| L1/L2 Global Y | 3405, 8180 | 14,317 | 13 | 3 | 161.7 |
| L1 Global Y + Rx、L2 Global Y | 3580, 12530 | 14,318 | 12 | 3 | 172.4 |

各オンラインROOTの14,323事象で入力 identity と Channel payload が一致した。
全 sequence が一意かつ連続で、EOS まで受付時の補正版と一致した。
確定・端数を合わせた全 Mille record を監査と照合し、accepted track の
欠落・重複と同じファイル内の版混在がないことを確認した。
端数は Pede 不適格として記録した。旧版候補は失効扱いになった。

各試験で Pede 実行と独立検証の時間窓に再構成監査と Mille ファイルが増加した。
混合補正の初回では Pede の時間窓に ROOT ファイルも約350 kB 増え、
検証中に約2.4 MB 増えた。ROOT の flush 間隔により、短い計算窓の
一部にはファイルサイズの増加が現れなかった。採用候補の Pede 子プロセスは
0.61–0.68秒、独立検証は12.6–17.1秒、公開から受付切替までは0.001秒未満–0.22秒。
EICrecon の最大 RSS は427–452 MiB。

独立100事象の tracking 効率は全採用候補で100%だった。版0から最終版への
residual RMS と平均χ²は、回転で14.52→11.95 µm／21.09→14.27、
複数層で32.43→13.94 µm／105.18→19.43、混合で33.66→14.16 µm／113.33→20.05。
混合試験では、Pede の局所χ²カットで1本が除かれたバッチのほか、Pede 出力の
丸め幅内でも独立計算との既定の照合許容差を超えたバッチがあった。
候補は棄却され、後続バッチの合格時に更新を再開した。

固定 Geometry の従来経路で既存8事象を再構成し、基準に対して Channel payload、
track 監査 JSON、Mille binary が一致した。既存 CTest は8件通過した。
回転版1で保存入力の entry `[0,3160)` を再処理し、fit の1,000事象、
計算・検証中および適用後の事象を含む3,160 entriesを別ROOTに保存した。
混合版1でも entry `[0,3680)` を再処理し、3,680 entriesを別ROOTへ保存した。
両方で入力 identity と Channel payload が一致した。受付切替 sequence と
物理的に補正を適用できる再処理区間は別に指定する。

## 再実行

ローカルの結果とスクリプトは `result/online_alignment_svt_final_20261215` に保存した。
`verification-*/` に EICrecon 起動引数、sender・Pede・EOS・受付境界、
補正版 XML、計測、各バッチの独立検証、`reco.root` がある。
`continuity.log`、`telemetry.log`、`combined-numeric.log`、`ctest.log`、
`legacy.log` に照合結果を保存した。結果ファイルはローカルに配置している。

参照のみのコマンド。

```sh
d=result/online_alignment_svt_final_20261215
cat "$d/continuity.log" "$d/telemetry.log"
```

実行コマンド。既存結果を保持するため新しい出力名を指定する。
profile 引数は `rotation`、`multilayer`、`combined` のいずれか。

```sh
export MILLEPEDE_PREFIX=external/online_alignment_runtime_20261213_local/install
d=result/online_alignment_svt_final_20261215
b=result/online_alignment_continuous_20261215/build
bash environment/run.sh python3 -B "$d/verify.py" verification-rotation-new rotation
bash environment/run.sh env \
  LD_PRELOAD=/work/result/online_alignment_eicrecon_20261214/build/src/algorithms/tracking/libalgorithms_tracking.so \
  python3 -B -m calibration.reconstruction.replay \
  --build "$b" --source "$d/channels.root" --first 0 --stop 3160 \
  --mailbox "$d/verification-rotation/mailbox" --version 1 --output "$d/replay-rotation-v1-new"
```

## MOSAIX への適用範囲

| 機能 | 共通化を維持する部分 | MOSAIX 側で接続・検証する部分 |
| --- | --- | --- |
| 入力と補正版 | 順序付き受付、`AlignmentService` の immutable snapshot、`AlignmentContextFactory`、入力 identity と版の監査 | RawHit／Channel への変換と安定したセンサーID。TF を分割する入力では親で割り当てた snapshot を全子事象へ渡す |
| Geometry と再構成 | 起動時の geometry／設定照合、aligned detector element と event ごとの ACTS context | DD4hep segmentation、ACTS surface との対応、局所測定軸と誤差モデル、seed／tracking。動的変換の全範囲で navigation と nominal volume の包含を検証する |
| Mille と Pede | 補正版別 writer、1,000 accepted tracks の確定、端数の記録、非同期 worker、parent 版と重複の照合 | sensor ID、parameter label、自由度、軸・符号・単位・pivot、基準センサーと拘束を profile で定義する。SVT の五層選択、cell ID のビット割り当て、直線 fit と局所微分を detector 側に置く |
| 候補検証 | 独立入力での parent／候補比較、合格した補正の公開と受付境界での切替 | MOSAIX の測定軸と track 選択で residual、χ²、効率の基準を決める。XML の再構築および変位・回転の許容域を検証する |
| 保存入力の再処理 | 半開区間の選択、入力と snapshot の SHA-256、別ROOT／pass の出力 | 保存 collection の対応と再構成 adapter。現行 CLI の再構成接続は `svt_holdout.py` を利用している |

SVT の `TelescopeMille` と `TelescopeSeed` には五層の構成、`TrackerMeasurementFromHits`
には CartesianGridXZ の測定面の想定がある。これらを MOSAIX の定義に接続する。
現行 `NativeMilleModel` はゼロ磁場・物質効果なしの直線モデルであり、
MOSAIX の運転条件で精度が不足する場合は track model と微分を検証し直す。
今回の検証範囲は SVT シミュレーション。

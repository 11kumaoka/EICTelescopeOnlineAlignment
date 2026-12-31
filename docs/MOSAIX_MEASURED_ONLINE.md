# MOSAIX 実測データの旧 Online Alignment（比較試験用）

ここでは、取得中に次の親 TF から Geometry を変更する旧方式の検証手順を説明する。
通常の反復 Alignment には [run.sh の手順](MOSAIX_RUN.md) を使う。

## Run 93 を再処理する

Run 93 の既存データを持つ checkout の直下で実行する。固定 EIC イメージ、
`external/current` の Pede、JSROOT、補正対応の `result/libalgorithms_tracking.so` を使う。
前の結果と MXCR は読み取り専用で使い、新しい出力を `result/run000093/online-*/` に格納する。

```bash
python3 -B -m validation.replay_mosaix_run93 --tracks 50
```

- 起動前に基準 Run の検証結果、マスク、Geometry、DAQ 順序、6 本の MXCR と provider のハッシュを照合する。基準は `result/run000093/geometry-trial-*/runs/run-93-*` の検証済み Run。複数ある場合は同じ `result/run000093` に `baseline.json` を置き、キー `directory` と `run_id` にフォルダー名を指定する。
- Mac 側で入力と設定を確認するだけなら NumPy のある Python で `--check` を付ける。通常起動時は Docker 内でビルド、CTest、Pede での全軸試験と Python 試験に合格してから受信を開始する。
- 既存のコンテナ内ループバックを使用する。受信は 5556、各 Plane は 5600、5601、5602、5603、5604、5606。Web 表示は Mac の 127.0.0.1 の空きポートで開く。Run 終了後も Ctrl+C まで表示を維持する。
- Periodic Trigger の MXTF では、どれか 1 層で Window ID が逆転した区間を全層で除外する。元の Trigger ID の組と、詰め直した TF ID は別々に記録する。送信区間と除外区間の和が重複なく 10 万区間になることを検証する。Hit-based 同期の動作は変わらない。

## 起動前の Pede 試験

模擬 Track 50 本の補正値と統計誤差を検証する。固定層なしでは Pede の `withmultipliers` を使い、
拘束条件をラグランジュ乗数で課す。全軸のとき Pede のログには 36 個の補正量と 9 個の乗数を
合わせて `nFitPar = 45` と出る。物理的に独立な自由度は 27 のまま。
全 36 個の統計誤差を独立計算と相対許容差 0.0001 で照合する。
試験結果は各再生フォルダーの `pede-preflight/` に保存する。
停止した場合は `pede.txt`、`millepede.log`、`millepede.res` を確認できる。

## 50 本ごとの処理

上の比較試験では、次のような設定で自動適用を有効にする。
Web Run Control からはこの試験を起動できない。

```json
{
  "alignment": {
    "online": true, "mode": "xyzrxyz", "fixed_layers": [],
    "min_layers": 5, "require_endpoints": true,
    "accepted_tracks_per_batch": 50, "diagnostics": false
  }
}
```

1. L0 と L5 の測定を含む 5 層以上の採用 Track を版ごとに数え、50 本ごとに独立に Fit する。端点測定の要求は端点の座標を固定しない。未完の組は記録のみ行う。
2. 次の 50 本のうち全 6 層に測定がある Track で、別 TF のデータを使って候補を検証する。同じ TF が学習側と重なれば棄却する。各 Track の局所 4 パラメータを補正前後で線形再フィットし、TF ごとの平均 χ²/NDF を比較する。この検証で新規に発見できる Track 数や ACTS の再構成効率は評価できない。
3. Pede の正常終了、独立解・誤差との整合、ランク、条件数、各軸の補正量と誤差を確認する。初期の選別値は独立 15 TF 以上、改善量から標準誤差の 3 倍を引いて 0.01 超。条件は [measured_quality.py](../calibration/alignment/measured_quality.py) で定義し、Configure 時に `measured_policy.json` へ保存する。警告、精度不足、判定不能の場合は適用しない。
4. 合格した候補を次の親 TF 境界で反映する。初回は最短でも 2 組の採用 Track が必要。切替後は新しい版で独立に集めたデータで直前の姿勢と比較する。有意に悪化した場合は保存した姿勢を新しい版として復元し、以後の更新を停止する。判定保留中は次の補正を適用しない。
5. 補正の残りと改善余地が誤差を含めて小さく χ²/NDF も十分な判定が、重ならない 2 組の検証で続いた場合に収束として更新を止める。停止要求と入力終了後は新たな更新を発行しない。

## 座標の基準

X はビーム軸、Y と Z は横方向、Rx・Ry・Rz は各層の中心まわりの回転。
`xyzrxyz` で `fixed_layers: []` を選ぶと、6 層の 36 個の量を全て補正対象とする。
並進 3 成分と回転 3 成分の平均、並進 3 成分の X に対する一次傾向を変えない
9 条件で基準を定め、独立な 27 自由度を解く。全体の絶対位置、距離スケールなどを
直線 Track だけで校正することはできない。傾斜面ではこの制約が物理的な弱い変形も制限し得る。
ビームの角度分布が狭いと X・Ry・Rz の精度が不足し、更新が見送られることがある。

任意の 2 層を固定する場合は `fixed_layers` に昇順で指定する。端点以外の組を使うときは
`require_endpoints` を false にする。`yz` と `yzrx` も選択可能。
Web の Correlations の基準層は表示用で、この設定に影響しない。

## 判定の確認

[Monitoring](MOSAIX_HIT_MONITORING.md) の Alignment で採否の内訳、Fit ごとの候補と独立検証、
適用版と復元履歴を見る。候補の表示単位は µm と mrad。正常に動作しても全候補が棄却されれば v0 のまま。

| 記録 | 内容 |
|---|---|
| `summary.json` | Run 93 再生全体の集計と除外した Trigger ID |
| `runs/<id>/online_alignment.json` | 現在の版、理由、更新回数、復元回数 |
| `runs/<id>/mailbox/jobs/v*-batch-*/result.json` | 各 Fit の結果、Pede 警告、失敗原因 |
| `runs/<id>/mailbox/jobs/v*-batch-*/quality/decision.json` | 次の組で検証できた候補の改善量と判定 |
| `runs/<id>/mailbox/v*.json` と `post-v*.json` | 適用開始位置と適用後の判定 |
| `runs/<id>/verification.json` | TF、PODIO、Monitoring、版ごとの Mille の整合性 |

整合性チェックの合格だけでは物理的な改善は保証されない。Run 93 用コマンドは
完全な組で 36 個の推定値が得られなかった場合、集計を残してエラーを返す。

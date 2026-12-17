# Simulation Timeframe の実行手順

初回開発の対象は保存済み Generator、単粒子 Geant4、Composer、仮定 Readout Response と観測 export。担当 worktree の固定 Docker 環境で段階別に実行する。各 CLI は前段の保存成果物を読み、別の CLI を内部起動しない。従来の単粒子 Digitization と Alignment は既存手順を使う。

初期検証 Geometry は既存の 7 層 radial SVT。Readout はそのうち SiMAPS 5 層の仮定モデル。段階別の実測結果とログは [STATUS](SIMULATION_TIMEFRAME_STATUS.md)、時間・観測・Truth の仕様は [契約](SIMULATION_TIMEFRAME_CONTRACT.md)。

## 準備

Docker を起動し、同じシェルで実行する。固定環境の既存依存ライブラリ、`TelescopeChannels`、`TelescopePhysicalGeometryAudit` を使う。未ビルドの場合は [ビルド手順](BEAM_PROFILE.md#実行) に従う。この worktree に既存結果がある場合は別の `run` を設定する。

```bash
run="result/timeframes_$(date +%Y%m%d_%H%M%S)"
bash environment/run.sh python3 -B -m geometry.prepare \
  --initialize-metadata --output-dir "${run}_geometry"
```

## A. 粒子を生成

```bash
bash environment/run.sh python3 -B -m simulation.generate_beam \
  --beam-profile simulation/config/kek_pfar_dec2026.json --events 128 \
  --output-dir "${run}_generation"
```

`primaries.hepmc3`、設定原本 `beam_profile.json`、生成面と時刻原点を含む `generation.json`、`complete.json` を保存する。Geant4 は別のタイミングで実行できる。

## B. 保存済み入力を Geant4 で輸送

```bash
bash environment/run.sh python3 -B -m simulation.geant4 \
  --beam generated --generated-beam "${run}_generation" \
  --geometry "${run}_geometry/nominal.xml" --build build/telescope \
  --seed 12345 --output-dir "${run}_transport"
```

`transport/events.edm4hep.root` に入射粒子ごとのイベント、`simulation.xml` に実際の輸送 Geometry を保存する。Geant4 は保存された HepMC3 を再利用し、ROOT の一次粒子を各入力に照合する。既存の `--beam pencil`、`broad`、`profile` も従来どおり使える。

## C. 真時刻を割り当てて TF を合成

```bash
bash environment/run.sh python3 -B -m simulation.timeframe_composer \
  --input "${run}_transport/transport/events.edm4hep.root" \
  --geometry "${run}_transport/simulation.xml" \
  --beam-profile "${run}_generation/beam_profile.json" \
  --config simulation/config/svt_timeframe_arrival.json \
  --output-dir "${run}_composer"

bash environment/run.sh python3 -B -m validation.check_simulation_timeframes \
  --input "${run}_composer/sim_timeframes.root" \
  --source "${run}_transport/transport/events.edm4hep.root"
```

`sim_timeframes.root` と、全到着・除外理由を含む `arrival_ledger.jsonl` を保存する。既定の検証設定は 1 ms × 5 TF で、同じ ROOT entry 0 を 1 ms の前後に再注入し、境界条件を検証する。

### 到着モデル

`--config` に渡す JSON の `arrival` で選択する。設定と出力のパスを新しく取れば Composer から再開できる。

| モデル | `arrival` の設定 | 動作 |
| --- | --- | --- |
| `explicit` | 昇順の `times_ps`、任意の `entries` | 指定時刻に入射。同時刻は設定順 |
| `poisson` | `rate_hz`、`seed` | 入射率に従い、ラン全体に Poisson 到着を生成 |
| `fixed_multiplicity` | `particles_per_tf`、`seed` | 各 TF に指定個数を入射。0 も有効 |
| `multiplicity_distribution` | `probabilities`、`seed` | 各 TF で粒子数を独立に抽選 |

粒子数指定の2モデルでは、各粒子の時刻を TF の半開区間
`[start_ps, end_ps)` の整数ピコ秒に一様に割り当ててから、TF 内で時刻順に並べる。
同時刻は有効。同じ設定と seed から同じ到着列を再生成できる。
分布のキーは先頭ゼロを付けない非負整数の文字列、値は 0〜1 の有限数値とする。
確率の合計は 1（絶対許容差 `1e-12`）にする。省略した粒子数の確率は 0。

ROOT entry は通常、到着順に 0 から割り当てる。`allow_reuse: false` では入力が
枯渇すると理由を台帳に記録して停止し、`true` では入力を循環する。
`explicit` で `allow_reuse: true` のときは `entries` で明示選択できる。
粒子の入射数は Hit 数と別に数える。入射が 0 の TF も出力し、前の TF から
到達した Hit はその真時刻の TF に収録する。必要な MCParticle と関連も保持する。

MOSAIX での実行例は [Beamtest 統合手順](MOSAIX_BEAMTEST_REPLAYER.md) を参照。

## D. 仮定 Readout と観測 export

```bash
bash environment/run.sh python3 -B -m simulation.timeframe_response \
  --input "${run}_composer/sim_timeframes.root" \
  --geometry "${run}_transport/simulation.xml" \
  --config simulation/config/svt_timeframe_response.json \
  --timing simulation/config/timeframe_timing_assumed.json \
  --output-dir "${run}_response"

bash environment/run.sh python3 -B -m simulation.timeframe_export \
  --input "${run}_response/digitized_timeframes.root" \
  --acquisition "${run}_response/acquisition.json" \
  --output-dir "${run}_export"

bash environment/run.sh python3 -B -m validation.check_timeframe_readout \
  --input "${run}_response/digitized_timeframes.root" \
  --acquisition "${run}_response/acquisition.json" \
  --export "${run}_export"
```

`digitized_timeframes.root` と `timing_truth.jsonl` は offline 検証用。RAW Replayer 担当と共有する入力は観測 export の `manifest.json` と `observed/*.jsonl`。再実行時は ROOT と同じ Response で作成した `acquisition.json` を組み合わせる。TF 分割を変えた出力との比較には、最後の検証コマンドに `--compare OTHER_DIGITIZED_ROOT` を追加する。

仮定の積算単位は SiMAPS の sensor・pixel・物理窓。窓内の沈着エネルギーから `threshold_ev`（既定 540 eV）で選別する。初期モデルに warm-up/drain はなく、始端や末尾の部分窓は診断へ残す。Noise、背景、dead time、実機 RAW 形式、DAQ の時刻合わせ、JEvent Unfolder は今回の工程に含まれない。

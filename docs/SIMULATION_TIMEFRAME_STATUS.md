# Simulation Timeframe 開発・試験記録

作業起点は `feature/mosaix-beam-profile` の `a524bc56999fad339372aad1be991ca5740873eb`。開始時の `pwd`、`git rev-parse --show-toplevel`、`git branch --show-current`、`git status --short`、`git worktree list`、`git rev-parse HEAD`、`git diff --stat` で確認した。担当 worktree と branch は指定どおり。AGENTS.md 指示ファイルは担当ルートと上位に見つからなかった。既存の Beam Profile 生成、Gun／profile 輸送、テスト、可視化、文書は作業資産として利用した。段階 1 の共有 Geant4・HepMC3 に必要な追加を行った。

参照した既存ファイルは `simulation/{beam_profile,hepmc3_writer,geant4,digitization}.py`、`simulation/config/kek_pfar_dec2026.json`、`calibration/workflow.py`、`validation/{test_beam_profile,test_hepmc3_writer,check_beam_transport,test_geant4,test_digitization}.py`、`docs/{BEAM_PROFILE,CONFIGURATION}.md`、`environment/run.sh`、TelescopeDigitization プラグイン、ETFB/ZeroMQ 契約。既存の Digitization/Alignment と他担当の実装には変更を加えていない。出力は新規の `result/` 配下へ保存し、commit・push・統合操作は行っていない。

## 段階 0 — 固定環境・型

固定 Docker で ROOT 6.38.00、Geant4 11.3.2、PODIO 1.7.0、EDM4hep 1.0.0、EDM4eic の package revision `7d7705d9bbd4794b1b875c04258e7d986aea8a47` を確認した。EDM4eic の C++ 辞書は PyROOT から確認した。実 ROOT で EDM 配列と `UserDataCollection<int64_t/uint64_t>` を組み合わせ、両型の範囲端、長時間の値、1 ps 差、負の EDM 時刻、MC relation を別 reader で読み戻した。並行列の型違い・長さ違いは拒否する。

- 実行は `bash environment/run.sh python3 -B -m unittest -v validation.test_timeframe_root`。初回ログは `result/timeframe_stage0/roundtrip.log`、環境は同ディレクトリの `versions.log`。
- 次は段階 A の `simulation.generate_beam`。[実行手順](SIMULATION_TIMEFRAMES.md#a-粒子を生成)

## 段階 1 — Generator と Geant4

`simulation/generate_beam.py` を追加し、HepMC3、設定原本、チェックサム、基準面を保存する。既存 `geant4.py` の `--beam generated` と HepMC3 読み戻しを追加し、Generator を別プロセスで再起動せずに輸送できる。

- 実行は `bash environment/run.sh python3 -B -m simulation.generate_beam --beam-profile simulation/config/kek_pfar_dec2026.json --events 128 --output-dir result/timeframes_generation`。
- 実行は `bash environment/run.sh python3 -B -m simulation.geant4 --beam generated --generated-beam result/timeframes_generation --geometry result/beam_profile_radial/nominal.xml --build build/telescope --seed 12345 --output-dir result/timeframes_transport`。
- 128 電子イベントを輸送し、再実行の ROOT QA 全件が一致。一次粒子の t0 は全件 0 ns。128 イベントで全 7 層に hit あり。SiMAPSHits／MPGDHits／ACLGADHits は 644／145／134 件。既存 `pencil`、`broad`、`profile` は各 16 イベントで輸送と完了票を確認。対象回帰 54 件が通過。
- 次は段階 C の `simulation.timeframe_composer`。[実行手順](SIMULATION_TIMEFRAMES.md#c-真時刻を割り当てて-tf-を合成)

## 段階 2 — Composer と Truth の読み戻し

`timeframe_composer.py` が明示 schedule／Poisson で arrival を計算し、`timeframe_root.py` が ROOT を保存する。各到着を台帳に記録し、入力枯渇や不正 hit の理由を保存する。整数時刻、元 collection/index、injection ID で Truth を結び直す。

- 実行は `simulation.timeframe_composer` と `validation.check_simulation_timeframes`。実 SVT の明示 schedule は `result/timeframes_composer_final`。コマンド引数と再現方法は [実行手順](SIMULATION_TIMEFRAMES.md#c-真時刻を割り当てて-tf-を合成) を参照。
- 5 TF、3 arrivals、連続 empty 3 TF、canonical hit **23 件**、TF 境界ちょうど **1 件**、arrival TF より後に保存した hit **7 件**。同じ入力を再注入したケースを含め、全 23 本の hit→MC と親・娘を別 reader で照合した。負の相対 MC 時刻は 2 件。ログは `result/timeframes_integration_final.log`。
- 固定 seed 456、1,800 particles/s の実 ROOT Poisson は 6 arrivals、44 hit と 44 hit→MC、empty 1 TF。1.25 ms × 4 TF に変更した明示 schedule では同じ 23 hit。ログは `result/timeframe_composer_variants.log`、設定コピーは `result/timeframe_integration_configs/`。
- 合成試験で量子化重複時刻、hit を作らない粒子、一部 source の空、期間外 hit、枯渇、unsupported 設定、int64 不正とオーバーフローを確認した。
- 次は固定 timing 参照の下記の試験、または段階 D の `simulation.timeframe_response`。

## 段階 3 — 固定 timing 適合

`simulation/_timing_reference/` に commit `44e8d6777a52ae862fca431f23fa9db36238838d` の対象 4 ファイルを byte 単位で比較して配置した。取得元、各 SHA-256、ライセンス表示、利用 API は [固定版の記録](../simulation/_timing_reference/README.md)。`timeframe_timing.py` は固定版の ClockDomain を使用し、必要な状態と iterator を保持する。

```bash
bash environment/run.sh python3 -B -m unittest discover -s simulation/_timing_reference/tests -v
bash environment/run.sh python3 -B -m unittest validation.test_timeframe_timing -v
bash environment/run.sh python3 -B -m simulation._timing_reference.timing_model \
  --config simulation/_timing_reference/configs/timing_assumed.json \
  --out-dir result/timeframe_reference_20261212
```

固定 Docker で参照 21 件、adapter 9 件が通過。小規模の比較で Truth 758 行、観測 752 行が一致した。独立時計、共通 periodic、同時刻優先順、有限桁の rollover、timestamp-only reset、pulse loss、Board drift、physics 0 を確認した。次は段階 D の窓応答。

## 段階 4 — 窓応答、Truth、観測のみの export

`timeframe_response.py`、`timeframe_export.py`、SVT 仮定設定、ROOT 検証 CLI を追加した。実行は `simulation.timeframe_response`、`simulation.timeframe_export`、`validation.check_timeframe_readout`。それぞれの入力は保存済みファイルを指定する。[実行手順](SIMULATION_TIMEFRAMES.md#d-仮定-readout-と観測-export)

- 実 SVT では 15 SiMAPS hit を使用し、保存 TF をまたぐ寄与が **8 件**、DATA が **11 件**、timing record が **1,037 件**。両端 partial window は 8 件。MPGD 5 hit と ACLGAD 3 hit は Truth に残した。ROOT は `result/timeframes_response_final/digitized_timeframes.root`、export は `result/timeframes_export_final/`。
- 別 reader で 15 寄与から対応する SimHit と MC を辿り、観測 JSONL の内容・source sequence を照合した。1 ms × 5 TF と 1.25 ms × 4 TF で **1,048 観測と物理窓・信号・全寄与が一致**。キャノニカル SHA-256 は `d8844c429c6af6afe1646603c0e32bf0a7a06c25554bae7be138f75bfc227815`。ログは `result/timeframes_readout_check.log`。
- 固定 Docker の `validation.test_timeframe_response` 5 件で、跨ぎ積算と threshold、wrapped 窓番号の分離、timestamp-only reset 前後の積算、marker が close DATA より先行、partial の除外、TF 幅変更、Truth が存在しない観測専用 ROOT から同一 export を確認した。ログは `result/timeframe_response_tests.log`。
- 最終回帰 `bash environment/run.sh python3 -B -m unittest discover -s validation` は 319 件すべて成功。ログは `result/timeframes_unittest_acceptance.log`。固定参照の 21 件は別途実行した。
- 再開する場合は保存した Composer ROOT から `simulation.timeframe_response`、観測のみを再生成する場合は Digitized ROOT と同じ run の `acquisition.json` から `simulation.timeframe_export` を実行する。

未実行は実機 MOSAIX 時計・response・RAW 形式との適合、Replayer 経由の network、DAQ の同定と再構成不変性。Noise/Background、dead time、warm-up/drain と性能評価も後続。RAW 担当へ渡す成果物は [観測 export の契約](SIMULATION_TIMEFRAME_CONTRACT.md#digitized-root-v1-と-export)。

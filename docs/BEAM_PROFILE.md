# KEK PF-AR MOSAIX ビームプロファイル

2026 年 12 月の KEK PF-AR ビーム条件を standalone npsim/Geant4 で生成する。既存の 7 層 radial telescope を初期検証に使う。生成器の座標変換と粒子サンプリングは Geometry に依存しない。

## 初期設定と座標系

[KEK PF-AR 設定](../simulation/config/kek_pfar_dec2026.json)は PDG 11 の電子を 2.0 GeV/c で生成する。ビーム中心は (0, 0) mm、横・縦の Gaussian σ は (11.1, 4.9) mm。運動量幅、平均角、角度幅、相関をゼロ、生成シードを 12345 とする。

測定された幅は第 1 層測定面での値で、測定面の正確な縦位置と測定 acceptance は未確認。初期設定では幅を生成面に適用する。センサー通過時の多重クーロン散乱は Geant4 が輸送中に扱い、入射角度幅には含めない。MOSAIX Geometry の座標系が確定したら、同じ生成器にその座標変換と生成面設定を与える。

| JSON キー | 意味 |
| --- | --- |
| `schema` | `beam-profile-v1` |
| `particle`, `pdg_id`, `mass_gev` | 既知種には `e-`、`e+`、`mu-`、`mu+`、`pi-`、`pi+`、`proton`、`neutron`、`gamma` を使用。組み込み表以外の種は PDG ID と静止質量を指定し、輸送には Geant4 が扱える PDG ID が必要 |
| `momentum_gev`, `relative_momentum_spread` | 運動量の大きさの Gaussian 中心（GeV/c）と相対 σ（無次元） |
| `center_mm`, `sigma_mm` | ビーム横・縦の生成面での中心と σ（mm） |
| `mean_angle_mrad`, `sigma_angle_mrad` | ビーム横・縦への投影角の中心と σ（mrad） |
| `correlation` | 順序が `(横位置, 縦位置, 横投影角, 縦投影角)` の対称 4×4 相関行列。対角 1、要素範囲は −1〜1 |
| `origin_mm`, `forward`, `horizontal` | Global XYZ での生成面原点、進行方向、横方向を指定するためのベクトル |
| `seed` | 独立生成器の非負整数シード。CLI の `--seed` は Geant4 輸送用 |

進行方向を正規化し、`horizontal` を進行方向に垂直な面へ射影して横軸を作る。縦軸は進行軸と横軸の外積。初期設定では原点が Global (249, 0, 0) mm、進行・横・縦方向が順に Global +X、+Y、+Z。投影角の傾きはそれぞれ `tan(angle_mrad / 1000)` で、両方の傾きを用いて方向を作り、運動量の大きさを掛ける。

4 次元の共分散は `C[i,j] = sigma[i] * correlation[i,j] * sigma[j]`。横・縦位置の相関は成分 [0,1] と [1,0]、横位置と横角の相関は [0,2] と [2,0] に設定する。半正定値の特異行列とゼロ幅を許容し、ゼロ幅の軸の非対角相関は 0 とする。運動量はこの 4 次元分布と独立に生成する。非正の運動量や前進方向を外れた投影角は再抽選するため、裾が大きく切れる設定では実際の平均と幅が入力した Gaussian の中心と σ からずれる。

別条件を試すときは設定を `result/` 以下の新しい JSON にコピーし、実行時の `--beam-profile` にコピー先を指定する。たとえば次の値で、中心座標、ビーム幅、角度、運動量幅、相関を設定できる。

```json
{
  "momentum_gev": 2.0,
  "relative_momentum_spread": 0.06,
  "center_mm": [2.0, -3.0],
  "sigma_mm": [4.0, 5.0],
  "mean_angle_mrad": [8.0, -6.0],
  "sigma_angle_mrad": [2.0, 3.0],
  "correlation": [
    [1.0, 0.2, 0.4, 0.0],
    [0.2, 1.0, 0.0, -0.5],
    [0.4, 0.0, 1.0, 0.15],
    [0.0, -0.5, 0.15, 1.0]
  ]
}
```

上は変更するキーの抜粋。ほかのキーはコピー元から引き継ぐ。運動量が 2.0 GeV/c で相対幅が 0.06 のとき、設定する運動量の σ は 0.12 GeV/c。エネルギーを指定したい場合、全エネルギー E と静止質量 m から `p = sqrt(E² − m²)` を求めて `momentum_gev` に入れる（自然単位系）。電子の 2.0 GeV/c は全エネルギー約 2.000000065 GeV に対応する。運動エネルギーから換算するときは、先に静止質量分を加えて全エネルギーを求める。

## 実行

担当 worktree のルートで実行する。Docker を起動し、固定イメージと依存関係を準備する。すでに `external/install` に既存の固定依存関係がある場合は、初回用のインストールコマンドを省く。ビルド済みの `build/telescope` を使う場合はビルド手順も省ける。 [固定環境と依存関係の詳細](QUICKSTART.md#environment-and-build)

```bash
unset TESTBENCH_CONTAINER TESTBENCH_IMAGE TESTBENCH_PLATFORM
bash environment/run.sh python3 -B environment/setup_dependencies.py
bash environment/run.sh cmake -S /work/localDetEICrecon/experimental/telescope \
  -B /work/build/telescope -DCMAKE_BUILD_TYPE=Release \
  -DTELESCOPE_BUILD_MILLE_PROBE=ON
bash environment/run.sh cmake --build /work/build/telescope -j2 \
  --target TelescopeChannels TelescopePhysicalGeometryAudit
```

次に既存の 7 層 radial Geometry を生成し、KEK プロファイルで輸送する。実行ごとに新しい `result/` 配下のディレクトリ名を使う。

```bash
run_id="$(date +%Y%m%d_%H%M%S)"
fixture="result/kek_radial_${run_id}"
run_dir="result/kek_profile_${run_id}"
bash environment/run.sh python3 -B -m geometry.prepare \
  --initialize-metadata --output-dir "$fixture"
bash environment/run.sh python3 -B -m simulation.geant4 \
  --geometry "$fixture/nominal.xml" --build build/telescope \
  --output-dir "$run_dir" --events 1024 --seed 12345 \
  --beam profile --beam-profile simulation/config/kek_pfar_dec2026.json

ls -lh "$run_dir/transport/events.edm4hep.root"
python3 -B -m validation.check_beam_transport "$run_dir/simulation_qa.json"
```

既存 Particle Gun で Phase A を再現する場合は、同じ Geometry と別の出力先を使用し、`--beam pencil --particle e- --energy-gev 2 --vertex-sigma-mm 0 11.1 4.9` を指定する。

`profile` モードのビーム条件は JSON に指定する。npsim には `--inputFiles` で HepMC3 ASCII を渡し、`--hepmc3.useHepMC3 true` でリーダーを選択する。HepMC3 の status 4 の入射粒子レコードで DDSim が読む生成頂点を与え、status 1 の輸送対象を各イベントに 1 粒子だけ記録する。生成時刻は 0、輸送後のヒット時刻（ns）は Geant4 が計算する。

固定イメージの npsim 1.4.7、DDSim/DD4hep 1.36、HepMC3 3.3.0、Geant4 11.3.2、ROOT 6.38.00 でこの入力と ROOT の読み戻しを確認した。

出力は従来と同じ `transport/events.edm4hep.root` と `simulation_qa.json`。追加の `beam_profile.json` と `primaries.hepmc3` に、使用した設定ファイルと入力イベントを保存する。`configuration.json` には両ファイルの SHA-256、生成座標系、輸送シード、npsim 引数を記録する。`complete.json` の作成前に各 ROOT イベントの status 1 の PDG・位置・運動量を生成値と照合し、ヒット時刻を読み取る。検証コマンドは初期設定の横・縦の平均、標本 σ、±1σ と ±2σ 内の割合をそれぞれの標準誤差の 5 倍以内で照合し、7 層の最初のヒット時刻の中央値を公称飛行時間と照合する。

## ROOT の可視化

固定イメージの podio と Matplotlib を使って、EDM4hep ROOT を直接読み取る。実行済みプロファイルから図を再生成するには、ROOT、保存した生成器 JSON、輸送に用いた Compact XML を指定する。

```bash
bash environment/run.sh python3 -B -m validation.plot_beam_transport \
  --input "$run_dir/transport/events.edm4hep.root" \
  --beam-profile "$run_dir/beam_profile.json" \
  --geometry "$run_dir/simulation.xml" \
  --output-dir "${run_dir}_qa" --title "KEK PF-AR"
```

相関付き検証の既存出力には次の入力を使う。これは公称運動量 2.3 GeV/c、相対運動量幅 0.06、生成シード 314159 の μ⁻ のデータ。粒子は `"particle": "mu-"` と `"pdg_id": 13`、位置・角度の設定は上記の JSON 抜粋と同じ。

```bash
qa_input=result/beam_profile_advanced
bash environment/run.sh python3 -B -m validation.plot_beam_transport \
  --input "$qa_input/events.edm4hep.root" --beam-profile "$qa_input/profile.json" \
  --geometry "$qa_input/simulation.xml" --output-dir result/advanced_profile_qa \
  --title "Correlated validation"
```

`beam_transport.pdf` の 4 ページと対応する PNG に、一次粒子の Beam X、Beam Y、X–Y、運動量、入射角 X/Y、4 組の位置と角度の散布図、層ごとのヒットマップと時刻分布を保存する。`metrics.json` は入力の識別情報、PDG・一次粒子数、各分布の統計量、設定値と標本の相関、層ごとの時刻統計を記録する。固定値の分布は縦線で表示し、片方が固定値の相関係数は未定義とする。

一次粒子の位置と入射角は生成面での値。ヒットマップは各 SimTrackerHit の位置をビーム横・縦軸へ投影した値で、時刻分布は全 SimTrackerHit の時刻（ns）。層は XML の `system`／`layer` CellID 定義から識別する。再利用時は `MCParticles` を含む EDM4hep ROOT、実行時のビーム座標系、ROOT コレクション名と対応する readout 定義を持つ Compact XML が必要。現在の可視化は Compact XML に直接記載された detector と readout を読む。

## Digitization への接続

既存 CLI に `profile` の完了済み ROOT と正しい Geometry audit を渡すと、`checked_simulation_binding` が `configuration.json` の `energy_GeV` を読む箇所で `KeyError` が発生した。ROOT の読み込みと公式 digitizer の起動より前に止まる。ROOT の全 1,024 イベントには `EventHeader`、`MCParticles`、`SiMAPSHits`、`MPGDHits`、`ACLGADHits` が揃っていた。

別の診断で、既存の `TelescopeDigitization.so` を EICrecon から直接起動すると、KEK プロファイルの 1,024 イベントを読み込み、既存のソースコレクションと 9 種類の RawHit 系コレクションを出力できた。この診断は公式 CLI の producer binding、来歴付与、投影を含まない。

現行 binding の `native-npsim-v1` は、記録した Gun 設定から `--enableGun` 以下の引数を再構成して照合する。`profile` の producer は `native-npsim-beam-profile-v1` を出力し、`--inputFiles` と HepMC3 リーダーを使う。ビーム条件は `generator.momentum_gev` などに記録される。

将来接続する場合、変更の起点は `simulation/digitization.py` の producer binding。スキーマ分岐を Gun 固有キーへのアクセス前に置き、従来の Gun 照合と返り値を維持する。プロファイル側では設定 JSON のコピーと HepMC3 を完了票の SHA-256、実ファイル、HepMC3 の実行引数に照合し、運動量設定、生成シード、輸送シードを意味の分かるフィールドで記録する。完了票、ROOT、Geometry と audit、イベント数、輸送シードの検査は共通で適用する。`digitize` と `project` は同じ binding を再検証するため、その経路を利用できる。変更後は入力・引数の改変を拒否するテストと、実 ROOT の digitization・投影テストが必要。Alignment Workflow の reconstruction seed は引き続き 1 GeV 電子用。

## 並行開発との接続

| 開発 | 合意する情報と既存の接続点 | 将来の変更が重なり得るファイル |
| --- | --- | --- |
| MOSAIX Geometry | Compact XML と依存 XML／プラグイン、生成面原点とビーム原点の座標系、進行・横軸、第 1 測定面と acceptance、SimHit コレクション名、CellID 定義、VolumeID と ACTS GeometryIdentifier の対応。生成器は座標ベクトルを受け取る。現行の輸送・Geometry audit と digitization は radial 7 層の構成を前提とする | `simulation/geant4.py`、`geometry/operations.py`、`simulation/digitization.py`、`localDetEICrecon/experimental/telescope/TelescopeDigitization.cc` と CMake |
| RAW Replayer | 現行 ETFB の `EventHeader` と名前付き `RawTrackerHit` コレクション、下流の `TelescopeChannels`、run/event ID、CellID と Geometry の対応、charge 規約、時刻の単位と基準。Geant4 の SimHit 時刻は ns、既存 digitizer の RawHit timestamp は整数 ps。実 DAQ 側の時刻規約を別途確認する | `streaming/serialization/schema/TelescopeTimeframe.fbs`、`streaming/zeromq/tools/TelescopeZmqSender.cc`、`calibration/run_control.py` |
| JEvent Unfolder | 現行は 1 DATA → 1 PODIO Frame → 1 JEvent。1 フレームを複数イベントに分ける場合は境界条件、子イベント ID、元フレームとの対応、DATA と JEvent のカウント、EOS を合意する。確認した HepMC3 の ROOT は `runNumber = 4294967295` なので、実 DAQ の run ID との対応も決める | `localDetEICrecon/experimental/telescope/streaming/TelescopeZmqEventSource.cc`、`calibration/run_control.py`、関連する streaming テスト |

確認時点では公開済みの 3 ブランチはいずれも共通ベース `a524bc5` と同じ。表は共有インターフェース上の変更候補。統合実行と他 worktree の未公開差分は確認範囲外。 [現行の ETFB 契約](../streaming/serialization/README.md) · [ZeroMQ と JEvent の契約](../streaming/zeromq/README.md)

## 単体テスト

```bash
python3 -B -m unittest validation.test_beam_profile validation.test_hepmc3_writer \
  validation.test_geant4 validation.test_digitization
```

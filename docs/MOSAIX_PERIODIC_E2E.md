# 6層 MOSAIX の周期トリガー再生

固定イメージを使う。ホストのリポジトリ直下から
`bash environment/run.sh bash` を起動し、以下は /work で実行する。
[統合ビルド](MOSAIX_BEAMTEST_ALIGNMENT.md) の build/step1、
result/libalgorithms_tracking.so、Mille/Pede を使用する。出力先は毎回新しくする。

## 1. Beam、Geant4、Digitization

```bash
set -e
cmake -S localDetEICrecon/experimental/mosaix_digitization -B build/digi
cmake --build build/digi -j2
r=$(mktemp -d result/periodic.XXXXXX)
echo "$r"
n=32
d=$r/small
mkdir "$d"
python3 -B -m simulation.generate_beam --events "$n" \
  --beam-profile simulation/config/mosaix_closure.json --output-dir "$d/beam"
python3 -B -m simulation.mosaix_geant4 --generated-beam "$d/beam" --output-dir "$d/sim"
python3 -B -m simulation.mosaix_digitization --geometry "$d/sim/geometry.xml" \
  --input "$d/sim/events.edm4hep.root" --build build/digi --output-dir "$d/digi"
```

2 GeV 電子の beam/primaries.hepmc3 から Nominal 72 Tile の Geant4 Hit を生成する。
digi/digitized.edm4eic.root と digi/digitization_qa.json に閾値なしの Cell 別結果が残る。
既存の Composer は同じ Geant4 Hit を直接読み、Response が窓内でエネルギーを合算して
540 eV の閾値を適用する。整数 keV に丸めた Digi 電荷を再利用すると精度を失うため、
Digi は閾値適用前の全 Cell と TF を照合するために使う。

## 2. 600 µs TF と Response ROOT

1 TF に電子1個を乱数で時刻配置する。全センサーとトリガーボードは
40 MHz、位相差とドリフトはゼロ。窓は 2,000 tick、周期は 24,000 tick。

```bash
python3 - "$d" "$n" <<'PY'
import json, sys
from pathlib import Path
cfg = Path('simulation/config')
out, n = Path(sys.argv[1]), int(sys.argv[2])
a = json.loads((cfg/'mosaix_timeframe_fixed_multiplicity.json').read_text())
a.update(tf_count=n, tf_duration_ps=600000000)
a['arrival']['particles_per_tf'] = 1
t = json.loads((cfg/'mosaix_timeframe_timing_assumed.json').read_text())
t['board'].update(period_ticks=24000, nominal_hz=40000000)
t['frame_count'] = n
t['sensors'] = [dict(t['sensors'][0], source_id=f'layer{i}', sync_period_ticks=2000) for i in range(6)]
for key, obj in [('arrival', a), ('timing', t)]:
    (out/(key+'.json')).write_text(json.dumps(obj, indent=2)+'\n')
PY
python3 -B -m simulation.timeframe_composer --input "$d/sim/events.edm4hep.root" \
  --geometry "$d/sim/geometry.xml" --beam-profile "$d/sim/beam_profile.json" \
  --config "$d/arrival.json" --output-dir "$d/composer"
python3 -B -m simulation.timeframe_response --input "$d/composer/sim_timeframes.root" \
  --geometry "$d/sim/geometry.xml" --config simulation/config/mosaix_timeframe_response.json \
  --timing "$d/timing.json" --output-dir "$d/response"
cat "$d/response/summary.json"
```

## 3. MXCR、TF Builder、MXTF、EICrecon

```bash
python3 -B -m validation.check_periodic_mxcr "$d"
cat "$d/built/builder.json"
python3 -B -m validation.check_periodic_tracking "$d"
```

最初のコマンドは response/digitized_timeframes.root と timing_config.json を照合し、
Response Adapter と mosaixReplayer/configs/mxcr_six_periodic.json で
mxcr/plane0.mxcr ～ plane5.mxcr を生成する。連続読出しのヘッダーは CONTINUOUS、
TRIGGER レコードは12窓ごと。Decoder と DirectTFBuilder を通し、全 TF の
窓番号と CellID の多重集合を照合して built/frames.jsonl を保存する。
末尾の境界トリガーは次の区間を閉じないため unclosed_final_tf が1件残る。
完結した TF は n 件、末尾は EOS n となる。

次のコマンドは JSONL から MosaixMxtfSender で MXTF を ZeroMQ 送信する。
parents-{0,1} は全 TF の RawHit と RecHit の監査、tracks-{1,4}-{0,1} は
worker 数と Clustering 設定ごとの Unfolder、ACTS、Mille と Monitoring の結果。
各 replay.json に起動引数、verified.json に照合済みの統計がある。

32 TF を確認後、同じ r のまま **n=7200、d=$r/full** と設定し、
手順1の mkdir から手順3まで繰り返す。以後は full を使う。

## 4. Online Alignment

```bash
python3 -B -m validation.check_mosaix_lifecycle --root "$r" --mode prepare --mxtf \
  --pool result/step5c2/inputs/samples.json
for w in 1 4; do
  python3 -B -m validation.check_mosaix_lifecycle --root "$r" --mode convergence \
    --mxtf --monitor --workers "$w" --output "$r/online$w"
  cat "$r/online$w/proof.json" "$r/online$w/verified.json"
done
```

保存済みの独立評価プールがない場合は [評価データ生成](MOSAIX_LIFECYCLE.md#pinned-replay)
の evaluation と second をこの r の下に作り、prepare の --pool 引数を省く。
評価用 JSONL は従来の独立 Geant4 サンプル。ハッシュ、Run、6層の画素組の重複を検査する。

再構成にのみ combined 変位を入れる。既定の Clustering OFF で v0 の TF 2100 直前までを送り、
承認を待って後続 TF を送る。送信を段階的に制御する再現試験であり、受信プロセスは継続する。
mille/ に版別の1,000本単位のバイナリ、mailbox/jobs/ に Pede と Holdout の結果、
mailbox/v1.json に実適用、mailbox/lifecycle.json に収束状態が残る。
Status 1 の許可は既存の Simulation 限定警告と独立解・品質検証に従う。

## 5. Web 表示

ホストの同じ作業ツリーで r に手順1の相対パスを設定し、次を実行する。

```bash
python3 -B visualization/mosaix/server.py --snapshots "$r/online4/snapshots" --port 8080
```

表示されたローカル URL で Correlations、Hit Maps、Data Quality、Tracks、
Alignment を開く。Run 42 の v0 と v1 を選択し、各層の平均・標準偏差、
χ²/NDF と Track 数を online4/verified.json と比較する。

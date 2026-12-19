# Step 2.4　可変基準層と6層のOffline検証

Step 2.3c のコミット 0bbe3ad から分離した開発。対象はシミュレーションである。
実測のL5、画素集中、GTA対応と時間同期の調査は [Step 2.3d](MOSAIX_SYNC.md) として継続する。
実機への適用、Onlineでの基準の自動選択・切替は行わない。

## 2.4a　設定と伝播

従来の設定省略時と mosaix_yz.json はL0・5固定、Y/Zの8自由度。
MosaixSplitting:alignmentConfig と Coarse CLI の --alignment-config に同じJSONを指定する。
例は calibration/alignment/config/mosaix_inner.json と mosaix_ends.json。

```json
{"schema":"mosaix-layer-rigid-v1","mode":"yzrx","fixed_layers":[1,4],"target_layers":[0,5]}
```

- fixed_layers は0–5の異なる整数2個。target_layers 省略時は残り全層。
  指定時は空、重複、範囲外、基準との重複を拒否。昇順で扱う。例では6自由度。
  非対象層はFineの局所Trackには参加し、大域微分を持たない。Coarseの線は指定2層だけで作る。
- Fineのモードは yz、yzrx、full、Rx、Ry、Rz。自動品質判定は従来通り yz と yzrx に限定。
  Coarse は独立の Y/Z/Rx 診断で、この設定の層選択を共有する。
- ラベルは 800002 + 100×物理層番号 + 軸番号（Y,Z,Rx,Ry,Rz が0–4）。
  例は800002–800004と800502–800504。参照変更でも同じ物理量の番号は変わらない。
- C++ MosaixParameters / Identity / Mille と Python mosaix.model が同じ設定を解釈。
  非既定の設定は固定層・対象層をidentityに含める。従来設定は既存形式を維持。
  承認件数、回転中心、累積変位の復元から中間4層の仮定を除去。
  既存の versioned_pede、Approval、Quality、Lifecycle はモデル順と入力の
  ファイルハッシュ、run、snapshot、versionを照合する。Holdoutでも設定を再照合する。
- 旧 translation-only の correction は引き続きmm専用。回転は versioned 経路を使う。
  旧回帰用の固定注入条件、SVT用の層番号、Monitoringの検出器相関図 ref0 はそのまま。
  Alignmentの選択層や補正ラベルにこれらの定数を使わない。監視用の対応表は
  monitor/alignment-monitor.json に既存の層別統計、設定、ラベル、snapshotと共に出力した。

## 2.4b　基準間隔と外挿

同じTF・開始時刻・窓幅で両基準に各1 Hitがある場合に限り、
t=(X−Xa)/(Xb−Xa) で Y/Z を線形予測する。0–1の外でも同じ式を用いる。
2 GeVの先頭4,800 TFで全15組を比較。各軸±10 mm、Rx ±5 mradの試験。
以下は最初の1,000参照線の結果。誤差は照射範囲外も含む剛体モデルでの外挿。

|基準|間隔 mm|必要粒子|4層中の最大端残差 µm|
|---|---:|---:|---:|
|0,5|250|1383|2.54|
|1,5|200|1374|2.51|
|0,4|200|1373|3.14|
|1,4|150|1362|3.10|
|0,3|150|1359|1.76|
|0,2|100|1336|3.45|
|3,4|50|1328|15.77|

検証用安全条件として現行50 mmピッチで2間隔以上、1,000参照線以上、
各基準の最大同一画素割合10%以下、各対象の対応率50%以上、
推定標準誤差 Y/Z 各3 µm以下・Rx 0.5 mrad以下とした。
隣接5組は診断のみ。ピークの競合、角度感度不足、欠層も棄却する。
段階試験ではさらに既存の独立Holdout条件を必須とする。これらは実測で未校正。

L1・4固定では1,000、2,000、3,000参照線で最大端残差3.10、1.50、0.70 µm。
入れ子サンプルであり、必要統計の普遍的閾値は決められない。
1,000本でRx標準誤差はL2・3で0.047–0.052 mrad、L0・5で0.070–0.075 mrad。
Geant4のPrimaryが各層1 Hitの事象を事後評価した。連続位置の直線予測誤差の
絶対値68.27%点は2 GeVで内挿4.88–4.99 µm、外挿8.37–8.41 µm、
20 GeVで内挿0.48–0.50 µm、外挿0.82–0.86 µm。多重散乱の影響と整合するが
物質を除いた比較ではなく、他の輸送効果も含む。裾を含むRMSも primary-transport.json に記録。

|L1・4固定の異常注入|必要粒子|誤対応/対応|
|---|---:|---:|
|Poisson Noise 0.2/層/窓|1977|0/3887|
|独立20%欠損|2186|1/3163|
|上記の複合|2838|1/2886|
|L1の窓を10%で+1|1524|0/3968|
|L1の窓を50%で+1|2766|0/3965|
|L1の窓を全て+1|不足|参照線0|

Noiseと欠損は1粒子1窓に再配置した試験。同期誤差は同じTF内の時刻キーをずらす試験。
境界を越える実際の転送はStep 2.3cの検査と区別する。

## 2.4c　6層それぞれの単独Closure

各軸0、±3、±100、±1000、±5000、±10000 µmとRx 0、±0.1、±1、±5 mradの
直積。各層847条件、計5,082条件。標準Geometryで再構成した親RecHitを剛体変換。
最大端残差は中心から Y ±13.0284、Z ±10.1176 mm の四隅で計算した。
全条件で対応付け後のPrimary CellID照合による誤対応観測は0。
1層のフィット中央値2.71–3.08 ms。統計の独立性は条件間にはない。

|対象|基準|最大端残差 µm|最大変位試験の補正後6層Track数|
|---|---|---:|---:|
|0|1,5|0.986|1470|
|1|0,5|0.672|1469|
|2|0,5|1.278|1467|
|3|0,5|1.138|1468|
|4|0,5|2.538|1470|
|5|0,4|3.137|1469|

各層 (+10 mm,−10 mm,+5 mrad) では独立2,400 TFの実XML再生で
全6層各1 Hitの1,707 TFを分母とし、6測定・外れ値なしTrackは補正前全て0。
補正後85.94–86.12%、名目86.06%。全層個別にCoarseゲート通過。
全5,082条件のCKF再実行ではない。補正後のACTS 72 Surfaceを理論位置・姿勢と照合。
候補生成はUnfolder後の子イベントを含むTF、選択はalignmentTracksのあるTFで集計。

## 2.4d　切替・独立データ・Rollback

mosaix_schedule.json のステージ配列で変更可能。各ステージは1,000本で閉じ、
同じTFの残りは次段に持ち込まない。異なるHoldoutとFine trainingを予約し、
同一スケジュールでのrun再利用を拒否。静的再構成の各プロセスはv0から始める。
stage.json に通算版、ステージ、設定とプランのSHA-256、XML、入力、fit_id、
採否、提案と適用量を保存。各段のMilleは別ディレクトリ、別snapshot。
Fineは1,000 Accepted Tracksで診断のみ。2 GeVの各段はPede status 1で適用なし。

1. L0・5に共通(+100,−100) µm、L1–4に最大±10 mmと±5 mradを設定。
   L0・5固定で0→86.60%に復旧。全層の絶対端残差最大143.35 µm、
   共通変位・傾き・共通Rxを除いた相対端残差最大1.68 µm。
2. L1・4に切替。新しいデータで85.56→83.70%となり棄却。
   L0・5に戻した次段も85.52→85.46%で棄却。2段とも適用量ゼロ。
3. 別の対照では第2段直前にL0・5へ逆符号の10 mmと5 mradを追加。
   切替後に0→83.70%で採用、相対端残差最大3.66 µm。第3段の84.09→83.91%は棄却。
   既存ゲートは大幅な改善を認めたが、無変位と同等とはいえない。
   3段の範囲で不要な繰り返し更新を抑止した。長期ドリフトの上限は未確定。

別に2 GeVのResponseと20 GeVの保存済みDigitizationを各7,200 TFで検証した。
20 GeVは1粒子を12窓のいずれかに乱数配置した時間制御サンプル。
両エネルギーともPeriodicとHit相関を独立再生し、方式間のMXTFハッシュと推定値の一致後に
CKFを共有した。先頭、中間、末尾各2,400 TFをCoarse、Holdout、Fineに割り当てた。
L1・4固定でL0・5に逆符号の10 mmと5 mradを同時注入。

|エネルギー|Coarse粒子|候補生成|6層Tracking・選択（前→後）|後χ²/ndf|Fine必要粒子|Pede|
|---|---:|---:|---:|---:|---:|---:|
|2 GeV|1362|100%|0→1435/1667|1.098|1581|1|
|20 GeV|1350|100%|0→1671/1674|0.674|1361|0|

20 GeVのFine正対照は別試験としてL0・5に逆符号の3 µmと0.15 mradを注入。
同じ入力を設定間で比較したため、別の独立統計として合算しない。
L1・4固定の12自由度で最初の1,000 Trackに1,372粒子、再構成9.09秒、
Pedeと独立解照合等0.51秒。4,800粒子ずつの独立検証2組を通過し、
共通Trackで層平均RMS 0.852→0.243 µm、χ²/ndf 0.685→0.666。
補正後の絶対端残差最大0.967 µm。新Geometryでさらに2バッチを収集。
L0・5のY誤差0.472–0.473 µmが上限0.400 µmを超え、両バッチとも統計不足。
正式収束は未達。対象をL0・5だけに絞る6自由度でも別途Pedeを確認した。

20 GeVの隔離Rollback試験はL1・4固定を維持し、既存テスト専用プラグインでL2に6 µmの障害を注入。
v0→承認v1→障害v2→v1を復元したv3。72 Surface完全一致、316イベント・312 Track一致、
古いRollback再送を拒否した。プローブ再送区間は統計に加えない。

## 2.4e　18自由度の診断

1バッチのACTS全層微分から、局所4変数を各TrackでQR消去。異なる基準のMilleを結合しない。
対角を1にしたNormal matrixを固有分解し最大固有値の10⁻¹⁰以上を有効とした。
共通Y/Z、各軸のXに対する一次傾き、共通Rx（中心の変位を含む）の5方向が不定。
自由系の条件数は無限大。5方向に直交する部分空間で同時解を求めた。
拘束に使う中心は現在の再構成Geometryから与え、Truthは使わない。
相対Closureは層ごとのY/Zの定数・一次成分とRxの平均を除く小角診断である。

|エネルギー|Rank|最小有効固有値|5拘束後の規格化条件数|L0・5固定|L1・4固定|
|---|---:|---:|---:|---:|---:|
|2 GeV|13/18|2.920×10⁻⁴|8256|14.30|16.24|
|20 GeV|13/18|3.245×10⁻⁴|7546|16.00|18.17|

5拘束後の条件数は使用した直交基底上の列規格化値。物理パラメータに戻した相関行列で
最大絶対非対角相関は0.9995、0.9994。Rxの最大標準誤差は1.17、1.16 mrad。
相対端残差はそれぞれ5.65、17.98 µm。L1・4固定では1.65、0.69 µm。
5拘束だけでは相対回転の弱モードが残るため、同時解は診断専用とした。
2層固定は6拘束で、基準間の相対Rxも固定する。基準自体のずれが残る場合は絶対位置を決定できない。

## 再実行と成果物

固定EIC Docker内の /work で実行。Step 2.3a/b/cの保存済み入力
result/{inputs,step5c2/inputs,positive,sync} と build/step1、result/libalgorithms_tracking.so を使用。
新しい出力先を使う。今回の結果は result/refs に保存。

```bash
set -e
cmake -S localDetEICrecon/experimental/telescope -B build/step1 -DTELESCOPE_BUILD_MOSAIX_MONITORING=ON
cmake --build build/step1 --target MosaixMille TelescopeStreaming MosaixRollbackTestSource MosaixMonitoring -j2
r=result/refs
mkdir "$r"
python3 -B -m validation.mosaix_reference_scan "$r"
python3 -B -m validation.mosaix_reference_scan "$r" --extreme
python3 -B -m validation.mosaix_references "$r" controls
python3 -B -m validation.mosaix_references "$r" positive
python3 -B -m validation.mosaix_reference_stages "$r/stages"
python3 -B -m validation.mosaix_reference_stages "$r/fault" --endpoint-fault
python3 -B -m validation.mosaix_reference_timing "$r/high"
python3 -B -m validation.mosaix_reference_timing "$r/high" --verify
python3 -B -m validation.mosaix_reference_modes "$r/modes"
python3 -B -m validation.mosaix_reference_rollback "$r/rollback"
python3 -B -m validation.mosaix_reference_transport "$r/primary-transport.json"
python3 -B -m validation.mosaix_reference_audit "$r"
python3 -B -m unittest discover -s validation
python3 -B -m unittest discover -s mosaixReplayer/tests
ctest --test-dir build/step1 --output-on-failure
```

grid*.json、comparison.json、extreme/*/comparison.json、high/comparison.json、
各段のstage.jsonとfit/record.json、positive/{decision,convergence}.json、
modes/{42,60}/modes.json、rollback/test/proof.json、podio.json を参照。
Closureの列順はY、Z、Rxで µm、µm、mrad。fitの生値・誤差はmm、mm、rad。

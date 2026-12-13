# Simulation Timeframe データ契約

## 入力・時間・所有

- Stage A の `beam_profile.json` は入射時刻の基準面を `origin_mm` と正規化した `forward` で定義する。HepMC3 の生成頂点は t=0、Geant4 の status 1 の一次粒子も t=0 ns。生成面と第 1 センサー面には距離がある。
- Composer の時間正本は Run 開始からの signed int64 ps。入力 ns の表現値を 1,000 倍し最近接整数へ丸め、ちょうど中間は偶数へ丸める。入力 event の t0=0 ns を確認し、MC 生成時刻と SimHit 時刻に個別に arrival を一度加算する。ps は保存単位。
- `tf_duration_ps × tf_count` を Run extent とし、併記した `run_duration_ps` は一致を要求する。端数 TF は現在の設定では受理しない。TF と窓は半開区間。終端の hit は次区間へ入り、Run 外の hit は台帳に記録する。
- 同時刻の arrival は明示 schedule 順または Poisson の抽選順。TF 内の各 Hit collection は真時刻、injection ID、元 object index 順。量子化で同じ ps になった粒子も保持する。
- TF は保存単位。装置の timestamp、oscillator、window、trigger、sequence は TF をまたいで進む。

## Composer ROOT v1

PODIO `events` カテゴリーは TF ごとに 1 Frame。すべての TF に同じコレクションを用意し、空 Frame 相当の TF も保存する。別カテゴリー `simulation_metadata` には schema、入力識別 SHA-256、設定、単位、ソフトウェア情報を文字列 JSON として置く。64 bit の正本は型付きコレクションに格納する。

| 列名 | 型と対応 |
| --- | --- |
| `SimTFId` | uint64、要素 1、0 始まり |
| `SimTFStartTimePs`、`SimTFDurationPs` | int64 ps、各 1 要素 |
| `ArrivalInjectionId`、`ArrivalSourceEntry`、`ArrivalTruthTimePs` | uint64、uint64、int64 ps。到着 TF 中の粒子ごとに 1 行 |
| `MCParticles`、元 SimTrackerHit コレクション | 標準 EDM4hep。time は保存 TF 開始からの相対 ns。負値や TF 幅超えは関連付け用オブジェクトで可能 |
| `MCParticleTruthTimePs`、`<Hit名>TruthTimePs` | int64 ps。対応する EDM コレクションと同じ長さと順序 |
| 上と同じ prefix の `EventTimePs` | int64 ps。元 event 内の時刻を量子化した値 |
| 同 prefix の `InjectionId`、`SourceEntry`、`SourceIndex`、`OwnerTF` | uint64。各 object の由来と canonical 所有 TF |
| 同 prefix の `IsCopy` | uint32、0/1。関連用コピーを識別 |

永続 ID は入力 ROOT SHA-256、元 entry、元 collection、元 object index、injection ID の組。元 EventHeader と PODIO ObjectID は永続 ID に使わない。Composer の SimHit 所有 TF は hit 真時刻で決まり、MC の所有 TF は入射真時刻で決まる。必要な MC の親・娘を複製し、SimHit→MC と親・娘の関係を出力 Frame 内へ張り直す。Readout では窓の所有 TF に必要な SimHit と MC をコピーする。集計には永続 ID を用いる。

## 仮定クロック・窓応答

Board の共通 periodic は 100 MHz × 100,000 ticks、センサーは独立 40 MHz 名目／SYNC 1,000 ticks。timestamp 32 bit、window・各種 trigger counter は各 16 bit が通常設定。実機 clock domain と初期値は未確定。通常設定では Board の drift／phase は 0、reset・pulse loss・physics trigger の注入なし。t=0 marker は試験 anchor。Board 周期数は Composer の TF 数とは独立で、drift 時に両境界の差を許す。各 sensor の drift、oscillator phase、SYNC phase、counter 初期値は個別設定。

Rollover は有限値の modulo 化。Timestamp-only reset は当該 timestamp のみを更新し、物理窓の識別や別 counter は維持する。共通 pulse 欠落は観測・local 受信数に反映する。順序は固定参照の reset → Board periodic → センサー periodic → SYNC → physics、その後に窓 close の DATA。同時 close の複数 pixel は CellID 順。データの timestamp と local trigger count は close 時点で取得し、local SYNC count は閉じた窓の有限番号を記録する。

SiMAPS の Compact XML の CartesianGridXZ から signed pixel x/z を decode し、pixel bit を除いた監査済み VolumeID を仮定 source に対応させる。物理統合キーは source、CellID、wrap 前の物理窓 index。全寄与を集め沈着エネルギーを eV 相当に換算し、最近接偶数丸めの後で閾値を適用する。二次粒子の hit も含む。MPGD と ACLGAD は Truth に保持するが応答範囲外。代表的な跨ぎ窓では所有 TF が古くても、DATA はその後の marker/SYNC の観測順序に従う。

## Digitized ROOT v1 と export

Digitized ROOT は Composer のコレクションを保ち、次の列を同じ Frame に加える。各グループ内の列長は一致し、ID は 0 始まり。

| 列グループ | 型・単位・関係 |
| --- | --- |
| `WindowSource`、`WindowIndex`、`WindowStartPs`、`WindowEndPs`、`WindowPartialFlags` | uint32、int64、int64 ps、int64 ps、uint32。保持した窓の行。flags は始端 1・末尾 2 の bit |
| `SignalWindow`、`SignalCellID`、`SignalSum`、`SignalDisposition`、`SignalObsSequence` | uint64 窓行 index、uint64 CellID、uint64 eV 相当、uint32、uint64。状態は 1=出力、2=閾値抑制、3=部分窓。観測 sequence は状態 1 のみ有効 |
| `ContributionSignal`、`ContributionHit` | uint64。保存 Frame 内の信号・該当 SimHit の行 index。反復する信号 index が全寄与を表す |
| `ObsSource`、`ObsSequence`、`ObsKind`、`ObsClockCounter` | uint32 source slot、uint64 source 内 sequence、uint32 レコード種別、uint64 に格納した有限 local timestamp |
| `ObsPeriodicId`、`ObsLocalTriggerCount`、`ObsLocalSyncCount`、`ObsPhysicsCount`、`ObsPattern`、`ObsSignal` | uint64 格納。各 counter は取得設定の幅。periodic ID は Board の有限観測。sensor は local 受信数。信号は eV 相当 |
| `ObsPixelX`、`ObsPixelZ` | signed int32 pixel 座標 |

`ObsKind` の有効列は 1=Board periodic、2=sensor periodic local 受信、3=sensor SYNC、4=Board physics と pattern、5=pixel DATA と窓・local trigger・信号。未使用 payload 列のゼロは欠損値で、JSONL では省略する。有効列に入る counter 値 0 は正当な観測。保存先 TF は窓開始が入る TF。run 前の開始は第 0 TF に記録する。部分窓の信号は Truth/診断用で、DATA は出力しない。空 TF、部分窓、marker の受信は readout 完了を保証しない。

観測 exporter は明示された `Obs*` だけを読み、出力を source sequence 順に整列する。`manifest.json` に公称周波数・counter 幅・source 一覧・ファイル名・件数、`observed/<source>.jsonl` に観測だけを出す。source slot は同じ run で得た `acquisition.json` の sources 配列に対応。ROOT の EventHeader、TF grouping、真時刻・設定・seed を export の入力や出力に使わない。Offline 対応は `(source_id, sequence)` と保存 ROOT の signal・contribution の行を辿る。将来の byte offset/record ordinal は RAW payload 外の対応表に載せる。

本 schema の有限 counter は EDM4eic RawTrackerHit の相対 ps とは別の観測量。RAW encoding と、観測のみから時計を対応させて行う RawTrackerHit 変換は後続工程。既存 ETFB v1 は観測 schema の搬送には使わない。

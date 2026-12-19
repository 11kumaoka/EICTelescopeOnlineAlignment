# Step 6.1　Hit同期と再構成の段階別性能

[Step 5.1](hit-mxtf.md) と同じ固定EIC Docker、JANA 1スレッド。
6層、2.5 kHz、積分50 µs、600 µs/TF、Heartbeat 100 ms。seed 1729。
各層GTA 1のみ、Zero Suppression有効、整数Offset、無雑音、効率100%。
粒子のWindowは重複を避け、1層1粒子1 Pixelの直線とした。
実機の1秒Heartbeatや多重粒子、全GTA、長時間の安定性を検証する試験は別途必要。

## 再現

Step 5.1のビルド設定で BUILD_TESTING を有効にする。下記の出力先は新規のパスを指定する。

```sh
mkdir -p result/sync61
bash environment/run.sh cmake -S localDetEICrecon/experimental/telescope -B build/hit -DBUILD_TESTING=ON
bash environment/run.sh cmake --build build/hit -j3 --target MosaixStageSink MosaixStageTimer
bash environment/run.sh python3 -B -m validation.profile_hit_mxtf --output result/sync61/wide --hwm 8192
bash environment/run.sh python3 -B -m validation.profile_hit_mxtf --output result/sync61/live --seconds 6 --hwm 8192 --live standard
bash environment/run.sh python3 -B -m validation.profile_hit_mxtf --output result/sync61/audit --seconds 6 --hwm 8192 --live audit
```

[測定スクリプト](../../validation/profile_hit_mxtf.py) はJSON結果と単調時計の生値を保存する。
--stages で transport rechit identify track monitor root both の一部も選択可能。
MosaixStageSink と MosaixStageTimer は測定用にのみロードする。

## 非同期受信の注意点

既定の EICrecon high_water_mark=10 では、非ペーシングのTracking試験で
記録済みの先頭1353 ACKのうち11回、連続ACK間隔が約5秒になった。
対応する停止はTrack Collection取得の外で起きた。送信側の既定ACKタイムアウトと同程度だが、
未応答の原因や再送回数はこのログだけでは確定できない。この試行は途中停止し、集計から除外した。
Step 5.1の既定設定で完走した試行でも同様の停止を観測した。

下記のEICrecon試験では high_water_mark を **測定時だけ8192** にした。
この設定は受信ソケットとReceiverWorkerキューの両方に影響する。
既定値および通信仕様に変更はない。単体の通信試験は両端の既定設定を使用。
大きなキューは一時的な処理待ちを吸収できるため、ACKレートだけによる性能判断は避ける。

## 段階別の結果

3秒相当のMXCRから5023 TF、45000 Pixel、7500粒子。段階ごとに新しいプロセスを使い、
同一の投影済みTF列を待ち時間なしで流した。時間は1回の観測値。後段ほど処理を追加した
累積測定であり、差分には起動後の初回初期化、処理の重なり、終了処理の変動が含まれる。

|処理|秒|TF/s|
|---|---:|---:|
|Builder単体|1.975|2544|
|MXTF Sender＋TCP＋検証受信|0.729|6892|
|SenderからEICrecon RecHitまで|1.090|4607|
|同＋Event Identification|1.592|3154|
|同＋Seed、ACTS、Ambiguity Solver、EDM変換|2.115|2375|
|Tracking＋Monitoring|2.119|2371|
|Tracking＋標準ROOT|2.878|1746|
|Tracking＋Monitoring＋標準ROOT|2.833|1773|

- Builderはメモリ上のMXCRチャンクから同期、TF生成、監査とSender入力のJSON化まで。
  受信ソケット、ファイル書込、送信は含まない。JSON化は0.254秒。JSON化を除く換算値は2919 TF/s。
- 後段はSenderの標準入力への最初の書込直前から受信プロセス終了まで。
  Builderの時間は含まない。通信単体にはSenderのJSON解析、FlatBuffers変換、TCP往復、復号、ACKとEOSを含む。
- 検出器処理は親RecHitの取得、子イベントへの分割、子のEDM Track取得の順に追加。
  Tracking条件でTrack取得に費やした時間の総和は0.801秒。遅延実行されるSeedやEDM変換も含む。
  ROOTの追加で約0.76秒増えた。Monitoring単独の増分は小さく、単発の差から有意な大小は判断しない。
- 標準ROOT＋Monitoringで、先頭から最後の子Track取得まで約2.03秒、残り約0.81秒は
  残余の親、終了通知、ファイル確定、プロセス終了など。先頭から最後のACK間のレートは3855 TF/s。
  受信済みでも未処理のTFがある。

## 等速再生

実際に別プロセスのReplayer・Builder・Sender・EICreconを起動し、6秒間で10023 TF、
90000 Pixel、15000 Track。両試験ともMonitoringと標準PODIO ROOTを有効にした。
詳細監査ありの条件ではMosaixParentAudit、MosaixChildAuditとMosaixTrackingの
JSONL出力・整合性検査を加えた。Builder側監査は共通。

|指標|標準|詳細監査あり|
|---|---:|---:|
|初期同期 s|0.659|0.669|
|最終Track取得まで s|6.134|9.978|
|終了確認まで s|7.063|10.420|
|終了込み TF/s|1419|962|
|確定チャンク受信→ACK 中央値 / P95 ms|48.6 / 286.2|54.6 / 268.3|
|確定チャンク受信→Track取得 中央値 / P95 ms|75.0 / 605.2|2738.0 / 3806.2|
|ACK観測→Track取得 中央値 / P95 ms|24.1 / 316.0|2693.3 / 3754.7|
|EICrecon最大RSS KiB|460688|463556|

ACKは送信側で観測した時刻。再構成完了は同じTFで最後のPhysicsEventの
MosaixTracksを取得した直後であり、ディスクへの永続化はこの時点で保証されない。
子のないTFは遅延の集計外。処理が速い場合はACKの送信側観測が後になることもある。
終了確認は50 ms間隔でプロセスを確認した時刻。時刻は同じコンテナの単調時計を使用。

初回受信を時刻0とした予定TF終端からTrack取得までの遅れの中央値を収録時刻1秒ごとに示す。
この値はHeartbeat待ちやBuilder受信前の滞留を含む近似値。

|収録秒|0–1|1–2|2–3|3–4|4–5|5–6|
|---|---:|---:|---:|---:|---:|---:|
|標準 ms|720|298|134|134|137|138|
|詳細監査あり ms|1184|1757|2455|3112|3473|3784|

この条件で最も大きな差は詳細なイベント監査の有無だった。通常のROOT出力でも処理余力は小さい。
本番経路と全件検証用の監査を分け、次段では既定キューでの停止要因も確認する必要がある。
標準条件では後半4秒の遅延増加が小さかったが、長時間の1667 TF/s維持は未確認。

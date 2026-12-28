# 実験用 PC での Plane 06 実測 MXCR 再生

対象は同じ Run の 50 µs/window のファイル 6 本。P05 は非読出しのまま設置する。
Geometry の `daq_planes` の順に L0〜5、mask 63。標準の P00 → P01 → P02 → P06 → P03 → P04 と、
先頭 2 枚を入れ替えた P01 → P00 → P02 → P06 → P03 → P04 のどちらでも配線表で確認する。
以下は P06 が L3 にある場合。静的な構成では 6 層の Hit を監視し、L0・L5 を固定する。
[実測オンライン補正](MOSAIX_MEASURED_ONLINE.md) は `plane06_config` の `--online` で全層の 3 軸並進・3 軸回転と 50 本単位の Fit を選択できる。

| plane06_config オプション | Tracking | Alignment の必要測定層 | 補正対象 |
|---|---|---|---|
| なし（既定） | 全6層 | 任意の5層以上 | L1・L2・L3（P06）・L4 |
| `--require-endpoints` | 全6層 | L0・L5 を含む5層以上 | L1・L2・L3・L4 |
| `--monitor-only-plane06` | P06を除く5層 | その5層すべて | L1・L2・L4 |
| `--track-plane06` | 全6層 | 全6層 | L1・L2・L3・L4 |

Web Run Control の「Tracking / Alignment」でも選択できる。既存 Run は変更しない。
既存 run.json をコピーして新しい Run 番号で Configure する場合、既定の運転には
`tracking.layers` を削除し、`alignment` に `"min_layers": 5` を追加する。
両端必須ではさらに `"require_endpoints": true` を追加する。
P06 除外に戻すには `min_layers` と `require_endpoints` を削除し、`tracking` に `"layers": [0,1,2,4,5]` を指定する。
どちらも省略すると全6層必須。反転は別途 Geometry で指定する。
層数は外れ値のない Track 上の異なる測定層で数える。欠測の座標は補わない。
独立検証のペア比較は引き続き全層に測定のあるサンプルを使う。

[統合版](MOSAIX_TESTBEAM.md)の初期インストール済み PC で、以下は同じ Bash セッションで行う。
外部データのファイル名や配線を推定しない。実測 X は従来 Geometry と同じ原点からの mm 値。
375 mm は試験専用。既存 Run は終了を確認してから更新する。

## 1. 更新とビルド

~~~bash
cd ~/eic/EICTelescopeOnlineAlignment
test -z "$(git status --porcelain)" || { echo "作業中の変更を確認してください"; exit 1; }
git switch feature/mosaix-beamtest && git pull --ff-only origin feature/mosaix-beamtest || exit 1
git rev-parse HEAD
unset TESTBENCH_IMAGE TESTBENCH_CONTAINER TESTBENCH_PLATFORM
export MILLEPEDE_PREFIX=/work/external/current
test -d external/current || export MILLEPEDE_PREFIX=/work/external/install
test -s result/libalgorithms_tracking.so || { echo "統合版の初期ビルドが必要です"; exit 1; }
bash environment/run.sh bash -ec '
  cmake -S localDetEICrecon/experimental/telescope -B build/step1 \
    -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=ON \
    -DTELESCOPE_BUILD_MOSAIX_SPLITTING=ON -DTELESCOPE_BUILD_MOSAIX_MONITORING=ON \
    -DTELESCOPE_BUILD_MILLE_PROBE=ON -DTELESCOPE_BUILD_STREAMING_SERIALIZATION=ON \
    -DTELESCOPE_BUILD_ZMQ_EVENT_SOURCE=ON -DTELESCOPE_BUILD_ZMQ_TRANSPORT=ON
  cmake --build build/step1 -j2
  ctest --test-dir build/step1 --output-on-failure
' || exit 1
bash visualization/mosaix/prepare.sh
~~~

## 2. 測定値と読み取り専用の入力

Run Number は取得台帳で確認する。MXTF 自体に DAQ の Run 番号と Plane 配線表は含まれない。
各入力の Run の同一性はファイル名だけで判断しない。下記で 3 プロセスを同一コンテナに置き、
127.0.0.1 で通信する。端末を閉じてもコンテナを停止しない。

~~~bash
read -r -p 'MXCR ディレクトリの絶対パス: ' raw
read -r -p 'Plane 06 実測 X [mm]: ' x
read -r -p 'Run Number: ' number
test -d "$raw" && test -n "$x" && test -n "$number" || exit 1
d=$(mktemp -d result/replay06.XXXXXX)
echo "$d"
image=eicweb/eic_xl@sha256:67c914295a92396040c3051360d70786df9c1ee8458264ad0b83cd1a8ccf3d05
common=$(git rev-parse --path-format=absolute --git-common-dir)
mkdir -p result/.environment
cid=$(docker run -d --rm --init --platform linux/amd64 \
  -e TESTBENCH_IMAGE="$image" -e MILLEPEDE_PREFIX \
  --mount "type=bind,source=$common,target=$common,readonly" \
  --mount "type=bind,source=$raw,target=/mxcr,readonly" \
  -v "$PWD:/work" -w /work/result/.environment "$image" sleep infinity) || exit 1
echo "$cid" > "$d/container-id"
inside06() { docker exec "$cid" bash -lc 'cd /work && exec "$@"' replay "$@"; }
control06() { inside06 python3 -B -m calibration.mosaix_run_control "$@"; }
inside06 python3 -B -m geometry.mosaix.planes --plane06-x-mm "$x" --output "$d/geometry.json" || exit 1
~~~

### P06 の横座標を一時的に反転する場合

上の Geometry 生成コマンドを次のコマンドに置き換える。出力先は新しい作業ディレクトリを使う。

~~~bash
inside06 python3 -B -m geometry.mosaix.planes --plane06-x-mm "$x" --flip-layer-x 3 --output "$d/geometry.json"
~~~

引数は DAQ Plane 番号ではなく、0 始まりの Geometry Layer 番号。複数層にはオプションを繰り返す。
この例では P06（L3）全体を中心の鉛直軸まわりに 180° 回転する。Monitoring X（global Y）は符号が反転し、
Monitoring Y（global Z）とビーム軸上の設置位置は維持される。面法線も反転する。
親 RecHit の再構成から有効。GTA 配線、ピクセル番号、CellID は変えない。別途左右交換を重ねない。
通常向きに戻す場合はオプションを外して新しい Geometry と Run を生成する。
既存 Run と保存済み ROOT には遡及しない。

## 3. 入力ファイル・chip・GTA の指定

~~~bash
python3 - "$d/wiring.json" <<'PY'
import json,sys
rows = [dict(plane=p,file="/mxcr/",chip="",gta_to_logical_tile=[]) for p in (0,1,2,6,3,4)]
with open(sys.argv[1],"x") as f:
    print(json.dumps(rows,indent=2),file=f)
PY
"${EDITOR:-vi}" "$d/wiring.json"
reference=0
inside06 python3 -B -m mosaixReplayer.plane06_config "$d" --run-number "$number" --reference-plane "$reference" || exit 1
cat "$d/geometry.json" "$d/planes.json" "$d/run.json"
~~~

- file は /mxcr/ 以下のファイルへのパス、chip はヘッダー source.chip_name と配線台帳を照合した値。
  gta_to_logical_tile は添字 0〜11 が GTA、値が論理 tile。配線に従い 0〜11 を一度ずつ使う。
  読出し対象が一部の GTA でも 12 要素を指定する。未入力や重複、chip 不一致は生成時に拒否する。
- Hit-based の場合だけ全行に active_gta（実際の GTA 番号の配列）と zero_suppression（真偽値）も記入する。
  Periodic では閉じる Trigger が必要。Hit-based では Heartbeat と相関に十分なビームヒットが必要。
- reference は DAQ Plane 番号。6 を指定すると Monitoring の基準は L3。変更は次 Run の Configure 前に行う。
  同期の基準は独立。上記設定では P00。設定ファイルは再生成で上書きしない。
- 生成した 2 ファイルの endpoint はコンテナ内専用。Replayer → Builder は 5600 + Plane 番号、
  Builder → EICrecon は 5555。実測 X、chip、tile、Run Number が正しいか開始前に確認する。

### 両端必須の 100 本単位で試す場合

上記の `plane06_config` の 1 行を次に置き換える。生成後の上書きはできない。

~~~bash
inside06 python3 -B -m mosaixReplayer.plane06_config "$d" --run-number "$number" \
  --reference-plane "$reference" --require-endpoints --tracks-per-batch 100 --fit-only || exit 1
~~~

Run 終了後、[Fit only](MOSAIX_RUN_CONTROL.md#alignment-の選別と-fit-only) は検証済みの完全バッチを計算する。
残りの Track は保存する。Geometry は v0 に固定する。既存 Run にはさかのぼって適用しない。

## 4. EICrecon を起動

~~~bash
out=result/mosaix-runs
control06 configure "$d/run.json" > "$d/configured.json" || exit 1
id=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["run_id"])' "$d/configured.json")
run="$out/$id"
echo "$run"
control06 start "$out" "$id" --detach
control06 status "$out" "$id"
~~~

running、identity_verified=true、ready.json の Run Number と endpoint を確認する。
必要なら status を再実行。専用の Run ディレクトリを使い、同じ番号の再処理は
[Run Control](MOSAIX_RUN_CONTROL.md)の --reprocess-of を参照する。

## 5. TempTF Builder と MXTF Sender

~~~bash
mode=periodic-trigger
# Trigger なしの場合は下記に切り替える
# mode=hit-correlation
test -s "$run/ready.json" || exit 1
inside06 python3 -Bu -m mosaixReplayer.direct_mxcr_zmq \
  --input-config "$d/planes.json" --output-dir "$run/builder" --sync-mode "$mode" \
  --mxtf-sender build/step1/streaming_zeromq/MosaixMxtfSender \
  --mxtf-ready "$run/ready.json" --run-number "$number" \
  --output-endpoint tcp://127.0.0.1:5555 --idle-ms 300000 --timeout-ms 5000 \
  --profile-stream > "$d/builder.log" 2>&1 &
builder=$!
for i in {1..120}; do test ! -s "$run/builder/ready.json" || break; sleep 1; done
test -s "$run/builder/ready.json" || { tail "$d/builder.log"; control06 stop "$out" "$id"; exit 1; }
~~~

Periodic Trigger の MXTF 出力は既定で逆転した Window ID の区間を全層とも除く。
比較用に無効化する場合だけ `--no-skip-reversed-stf` を指定する。除外区間は `builder/audit.jsonl` に記録する。
Trigger ごとの送信を使う場合は下の Replayer に `--trigger-synchronized` を指定する。
[各オプションの条件](../mosaixReplayer/docs/direct-mxcr-tf.md) も確認する。

## 6. Web Monitoring と MXCR Replayer

~~~bash
python3 -Bu visualization/mosaix/server.py --port 8080 --snapshots "$run/snapshots" \
  --alignment-run "$run" --window-log "$run/builder/subtf-windows.jsonl" > "$d/web.log" 2>&1 &
web=$!
inside06 python3 -Bu -m mosaixReplayer.mxcr_filesink send "$d/planes.json" \
  --chunk-size 32768 --timeout-ms 120000 --end-marker > "$d/replay.log" 2>&1 &
replayer=$!
control06 status "$out" "$id"
~~~

ブラウザで http://127.0.0.1:8080/ を開く。最初の Snapshot までデータ待ちになる。
Builder は各 TF の送信前に builder/acquisition.jsonl に取得時刻の原点を記録する。
この経路では monitoring.builder_acquisition=true を使用する。再生速度を物理時間として扱わない。
Replayer は送信前にファイル全体を検査するため、大容量データは idle-ms に余裕を持たせる。

## 7. 終了・確認

~~~bash
wait "$replayer" && wait "$builder"
control06 status "$out" "$id"
# completed を確認後
control06 verify "$out" "$id"
ls -lh "$run"/{reconstructed.root,monitoring.root,verification.json}
~~~

verifying は終了後の検査中または Fit only の実行中を示す。Docker の負荷によっては数分かかるため、
completed または failed まで status を再確認し、検査中にコンテナを終了しない。
失敗時は replay.log と builder.log を確認する。上流停止時は同じコンテナで
`control06 stop "$out" "$id"` を実行し、受付済み TF の完了と外部 EOS を区別する。
Operator Stop は上流を停止しない。全プロセス終了後、Web を閉じる場合は
`kill "$web"`、コンテナ終了は `docker stop "$cid"`。入力は変更しない。

この手順は Run Control の v0 固定、Mille 保存モード。Fit only 指定時は `alignment_fit.status` も確認する。実測への自動補正適用は含まない。
独立 Pede・品質評価による自動 Geometry 更新の試験は [シミュレーション手順](MOSAIX_PLANE06.md)を参照。

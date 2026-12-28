"use strict";
const $ = id => document.getElementById(id);
const form = $("configure"), fields = form.elements, article = document.querySelector("article");
let options, selected = "", rows = [], pending = false, serial = 0, allowed = {};
const base = () => "/api/" + $("root").value;
const address = () => base() + "/runs/" + selected;
const text = (id, value) => { $(id).textContent = value ?? "未確認"; };
const message = (id, value = "") => { text(id, value); $(id).hidden = !value; };
const time = value => value ? new Date(value).toLocaleString("ja-JP", {hour12:false}) : "—";
const verdict = value => value === true ? "確認済み" : value === false ? "未確認 / 不合格" : "未確認";
const yes = value => value === true ? "あり" : value === false ? "なし" : "未確認";
function node(tag, value) {
  const el = document.createElement(tag);
  el.textContent = value ?? "未確認";
  return el;
}
function control() {
  for (const id of ["start","stop","verify"]) $(id).disabled = pending || !allowed[id];
  for (const id of ["save","new","root","refresh","status"]) $(id).disabled = pending || !options;
  $("submitStop").disabled = pending || !allowed.stop;
  $("history").inert = pending;
}
async function api(path, data) {
  const response = await fetch(path, data ? {method:"POST", headers:{"Content-Type":"application/json","X-Mosaix":"1"},
    body:JSON.stringify(data)} : {});
  const body = await response.json();
  if (!response.ok) throw Error(body.error || response.statusText);
  return body;
}
function drawHistory() {
  const term = $("filter").value.trim().toLowerCase();
  const buttons = rows.filter(r => r.run_id.includes(term)).map(row => {
    const b = node("button",""), line = node("div",""), status = node("span",row.status);
    b.dataset.run = row.run_id;
    b.setAttribute("aria-current", String(row.run_id === selected));
    line.className = "row";
    status.dataset.status = row.status;
    line.append(node("b","#" + row.number),status);
    b.append(line,node("code",row.run_id.slice(-8) + " · " + time(row.at)));
    b.title = row.run_id;
    b.onclick = () => select(row.run_id);
    return b;
  });
  $("history").replaceChildren(...(buttons.length ? buttons : [node("p","該当する Run はありません")]));
}
function list(id, entries) {
  $(id).replaceChildren(...Object.entries(entries).flatMap(([label,value]) => {
    const dd = node("dd", typeof value === "boolean" ? verdict(value) : value);
    if (typeof value === "boolean") dd.className = value ? "good" : "bad";
    return [node("dt", label),dd];
  }));
}
function render(d) {
  const s = d.state, p = d.progress, r = d.verification, fit = s.alignment_fit;
  article.hidden = false;
  allowed = d.actions;
  text("number","Run #" + s.run_number);
  text("rid",s.run_id);
  text("badge",d.display);
  $("badge").dataset.status = d.display;
  const phases = {
    configured:"設定確定済み。Start で EICrecon を起動します。",
    starting:"起動中です。Receiver の準備完了を待っています。",
    running:s.identity_verified ? "Receiver 準備完了 · TF 受付中" : "実行プロセスを確認できません。このコンテナから Stop はできません。",
    stopping:"Stop 要求受付済み · 新規 TF の受付終了を待っています。停止は未完了です。",
    draining:p.drained ? "Drain 完了 · 出力確定中" : "新規受付終了 · 受理済み TF の Drain 中です。",
    verifying:"EICrecon 終了 · 成果物と完全性を検証中です。",
    completed:"終了処理と自動検証が完了しました。",
    failed:"Run は失敗しました。終了理由を確認してください。",
    incomplete:"実行状態を確定できません。ログと Supervisor を確認してください。"
  };
  text("phase",d.display === "verifying" && fit?.status === "running"
    ? "出力検証に合格しました。Pede で補正量を計算中です（Geometry v0 固定）。" : phases[d.display]);
  const problems = [s.drain_timed_out && "Drain タイムアウト · 自動強制終了は行いません。",
    s.error, fit?.error, r.error, r.errors && JSON.stringify(r.errors)].filter(Boolean);
  message("error",problems.join("\n"));
  for (const id of ["accepted","finished","queue"]) text(id,p[id]?.toLocaleString("ja-JP") ?? "—");
  text("basis",p.buffered ? "監査ログの反映には遅延があります。— は未取得です。" : "受付終了・処理完了の記録に基づく件数");
  const order = s.manifest?.daq_planes;
  list("details",{...(order ? {"DAQ → Layer": order.map((p,i)=>planeLabel(p,i)).join(" / ")} : {}),"開始":time(s.started_at),"終了":time(s.ended_at),"終了理由":s.reason ?? p.reason,
    "受付終了理由":s.termination_reason ?? p.reason,"Drain":s.drain_timed_out ? "タイムアウト" : p.drained ? "完了" : s.phase ?? "—",
    "外部 EOS 受信":yes(s.external_eos_received),"終了コード":s.exit_code,
    ...(d.online ? {"Geometry":"v" + d.online.version,"Online alignment":d.online.state,
      "判定":d.online.reason,"更新 / 復元":d.online.updates + " / " + d.online.rollbacks} : {}),
    "Physics Events":r.events,"Resolved Tracks":r.tracks,"Alignment 採用 Track":r.selected,
    "完成 Batch":r.complete_batches,"未完成 Batch の Track":r.partial_tracks,"保存先":d.directory});
  list("results",{"総合判定":r.passed,"TF 完全性":r.accepted_tf_complete,"Receiver ACK":r.ack_identity_verified,
    "Sender ACK":r.sender_ack_verified,"PODIO ROOT":r.podio_verified,"Monitoring":r.monitoring_verified,
    "Alignment 保存":r.alignment_verified,"データ検証":r.data_verified,"外部 Stream 完了":r.external_stream_complete ? "確認済み" : "未確認",
    ...(fit ? {"Pede fit":fit.status,"Pede 完全バッチ数":fit.batches} : {})});
  text("config",s.manifest ? JSON.stringify(s.manifest.config,null,2) : null);
  text("verify",d.rechecking ? "Verify 実行中…" : "Verify");
  const open = new Set([...$("checks").querySelectorAll("details[open]")].map(el=>el.dataset.id));
  const checks = d.rechecks.map(check => {
    const el = document.createElement("details");
    el.dataset.id = check.report_path;
    el.open = open.has(el.dataset.id);
    const summary = node("summary",time(check.verified_at) + (check.passed ? "　合格" : "　不合格") +
      "　·　データ " + verdict(check.data_verified));
    summary.className = check.passed ? "good" : "bad";
    el.append(summary,node("pre",JSON.stringify(check,null,2)));
    return el;
  });
  $("checks").replaceChildren(...(checks.length ? checks : [node("p","再検証の記録はありません。")]));
}
async function refresh(history = false) {
  if (pending) return;
  const ticket = ++serial;
  try {
    if (history) {
      const data = await api(base()+"/runs");
      if (ticket !== serial) return;
      rows = data;
      drawHistory();
    }
    if (selected) {
      const detail = await api(address());
      if (ticket !== serial) return;
      render(detail);
    }
    $("health").className = "ok";
    text("health","Connected");
  } catch (e) {
    if (ticket !== serial) return;
    allowed = {};
    $("health").className = "";
    text("health","取得エラー");
    message("error","最新状態を取得できません。 " + e.message);
    if (!article.hidden) {
      text("badge","未確認");
      $("badge").dataset.status = "incomplete";
      text("phase","表示中の数値は前回取得時点の記録です。");
    }
  } finally {control();}
}
function select(id) {
  if (pending) return;
  selected = id;
  sessionStorage.setItem("mosaix", JSON.stringify([$("root").selectedOptions[0].text,id]));
  fields.output.value = $("root").selectedOptions[0].text;
  form.hidden = !!id;
  article.hidden = true;
  message("notice"); message("error");
  allowed = {};
  control();
  refresh(true);
}
const active = () => [...$("layers").querySelectorAll("input:checked")].map(box=>Number(box.value));
const planeLabel = (p,i) => "P"+String(p).padStart(2,"0")+" · L"+i;
const planeOrder = () => options.daq_planes?.[fields.geometry.value];
const plane06Mode = () => $("plane06-control").hidden ? null : fields.plane06Mode.value;
function detector() {
  const order = planeOrder();
  // DAQ labels identify the setup. Their positions determine the logical layers.
  $("plane06-control").hidden = order?.length !== 6 || ![0,1,2,3,4,6].every(p=>order.includes(p));
  $("layers").querySelectorAll("input").forEach((box,i)=>{
    const label = order ? planeLabel(order[i],i) : "L"+i;
    box.parentNode.lastChild.textContent = label;
    fields.reference.options[i].text = label;
    if (order) box.checked = true;
    box.disabled = !!order;
  });
  const layers = active();
  text("layerCount",layers.length + " / 6");
  fields.hits.max = layers.length - Number(plane06Mode() === "exclude");
  for (const opt of fields.reference.options) opt.disabled = !layers.includes(Number(opt.value));
  if (fields.reference.selectedOptions[0]?.disabled) fields.reference.value = layers[0] ?? "";
  const svg = $("planes");
  svg.replaceChildren();
  for (let i=0;i<6;i++) {
    const plane = document.createElementNS(svg.namespaceURI,"path");
    plane.setAttribute("d","M"+(i*37+14)+" 24l48-20v70l-48 20z");
    plane.setAttribute("stroke",layers.includes(i) ? "#0a8a81" : "#a6b4c7");
    plane.setAttribute("fill",layers.includes(i) ? "#3bd7ba66" : "#e8ecf4aa");
    svg.append(plane);
  }
}
function config() {
  const val = k=>fields[k].value, num = k=>Number(val(k)), flag = k=>fields[k].checked;
  const layers = active(), order = planeOrder(), mode = plane06Mode();
  return {run_number:num("run_number"),geometry:{config:val("geometry"),pose:val("pose")},
    endpoint:val("endpoint"),active_layers:layers,workers:num("workers"),clustering:flag("clustering"),
    max_raw_hits_per_tf:num("max_raw_hits_per_tf"),
    ...(val("pixel_mask_file") ? {pixel_mask_file:val("pixel_mask_file")} : {}),
    unfolder:{min_track_hits:num("hits"),search_window_range:num("window"),
      event_identification:val("event_identification"),search_time_ns:num("search_time_ns"),
      min_coincident_layers:num("min_coincident_layers"),recovery_min_layers:num("recovery_min_layers"),
      recovery_max_residual_z_mm:num("recovery_max_residual_z_mm")},
    tracking:{chi2_cut_off:num("cut"),...(mode === "exclude" ? {layers:layers.filter(i=>order[i]!==6)} : {})},
    alignment:{accepted_tracks_per_batch:num("batch"),diagnostics:flag("diagnostics"),
      ...(mode === "any5" || mode === "endpoints" ? {min_layers:5} : {}),
      ...(mode === "endpoints" ? {require_endpoints:true} : {}),
      ...(flag("online") ? {online:true,mode:val("alignment_mode"),
          fixed_layers:val("fixed_layers") ? val("fixed_layers").split(",").map(Number) : []} :
          flag("fit_only") ? {fit_only:true} : {})},
    monitoring:{reference_layer:num("reference"),snapshots:flag("snapshots"),
      ...(flag("builder_acquisition") ? {builder_acquisition:true} : {})},output_directory:val("output")};
}
async function act(action) {
  if (pending || (action !== "configure" && !allowed[action])) return;
  pending = true;
  ++serial;
  control();
  message("error");
  message("notice",action === "verify" ? "再検証を実行中です。元の終了状態は保持されます。" : "要求を送信中…");
  let result, failure;
  try {
    result = action === "configure" ? await api(base()+"/configure",config()) :
      await api(address()+"/"+action,action === "stop" ? {confirm:selected} : {});
  } catch (e) {failure = e.message;}
  pending = false;
  if (action === "configure" && result) return select(result.run_id);
  await refresh(true);
  if (failure) {
    message("notice");
    message("error",failure);
  } else if (action === "verify") {
    message("notice",result.passed ? "再検証に合格しました。" : "再検証は不合格です。Verify history を確認してください。");
  } else if (action === "stop") {
    message("notice",result.accepted ? "Stop 要求受付済み。停止完了は上の状態で確認してください。" : "すでに受付終了済みです。");
  } else message("notice");
}
async function init() {
  options = await api("/api/options");
  const c = options.defaults;
  $("dashboard").href = options.dashboard;
  options.outputs.forEach((root,i)=>{ $("root").add(new Option(root,i)); fields.output.add(new Option(root,root)); });
  options.pixel_masks.forEach(path=>fields.pixel_mask_file.add(new Option(path,path)));
  options.geometries.forEach(g=>fields.geometry.add(new Option(g,g)));
  const defaults = {run_number:c.run_number,endpoint:c.endpoint,pose:c.geometry.pose,workers:c.workers,
    max_raw_hits_per_tf:c.max_raw_hits_per_tf ?? 0,
    event_identification:c.unfolder.event_identification ?? "time",search_time_ns:c.unfolder.search_time_ns ?? 50000,
    min_coincident_layers:c.unfolder.min_coincident_layers ?? 5,recovery_min_layers:c.unfolder.recovery_min_layers ?? 4,
    recovery_max_residual_z_mm:c.unfolder.recovery_max_residual_z_mm ?? 1,
    hits:c.unfolder.min_track_hits,window:c.unfolder.search_window_range,cut:c.tracking.chi2_cut_off,
    batch:c.alignment.accepted_tracks_per_batch};
  for (const [key,value] of Object.entries(defaults)) fields[key].value = value;
  fields.clustering.checked = c.clustering;
  fields.diagnostics.checked = c.alignment.diagnostics;
  fields.fit_only.checked = c.alignment.fit_only ?? false;
  for (let a=0;a<6;a++) for (let b=a+1;b<6;b++)
    fields.fixed_layers.add(new Option("L"+a+" / L"+b,[a,b].join(",")));
  fields.online.onchange = () => {
    const online = fields.online.checked;
    fields.fit_only.disabled = online;
    fields.alignment_mode.disabled = fields.fixed_layers.disabled = !online;
    if (online) {
      fields.fit_only.checked = false;
      fields.batch.value = 50;
      if (planeOrder()) fields.plane06Mode.value = "endpoints";
      detector();
    }
  };
  fields.fixed_layers.onchange = () => {
    if (plane06Mode()==="endpoints" && fields.fixed_layers.value && fields.fixed_layers.value!=="0,5") {
      fields.plane06Mode.value = "any5";
      detector();
    }
  };
  fields.snapshots.checked = c.monitoring.snapshots;
  fields.builder_acquisition.checked = c.monitoring.builder_acquisition ?? false;
  for (let i=0;i<6;i++) {
    const label = node("label","L"+i), input = document.createElement("input");
    input.type = "checkbox"; input.checked = c.active_layers.includes(i); input.value = i;
    label.prepend(input); $("layers").append(label);
    fields.reference.add(new Option("L"+i,i));
  }
  fields.reference.value = c.monitoring.reference_layer;
  detector();
  $("layers").onchange = detector;
  fields.geometry.onchange = detector;
  fields.plane06Mode.onchange = detector;
  form.onsubmit = event=>{event.preventDefault();act("configure");};
  $("filter").oninput = drawHistory;
  $("refresh").onclick = $("status").onclick = ()=>refresh(true);
  $("new").onclick = $("root").onchange = ()=>select("");
  fields.output.onchange = ()=>{ $("root").value = fields.output.selectedIndex; select(""); };
  $("start").onclick = ()=>act("start");
  $("verify").onclick = ()=>act("verify");
  $("stop").onclick = ()=>{text("target",selected);$("confirm").showModal();};
  $("cancel").onclick = ()=>$("confirm").close();
  $("submitStop").onclick = ()=>{$("confirm").close();act("stop");};
  const [root,id] = JSON.parse(sessionStorage.getItem("mosaix") || "[]");
  const index = options.outputs.indexOf(root);
  $("root").selectedIndex = Math.max(0,index);
  select(index >= 0 ? id : "");
  let ticks = 0;
  setInterval(()=>refresh(++ticks % 5 === 0),1500);
}
init().catch(e=>message("error",e.message));

"use strict";

const API = "/api/v1";
const POLL_INTERVAL_MS = 1500;
const ACTIVE_STATES = new Set([
  "STARTING", "RECEIVER_READY", "RUNNING", "STOPPING", "DRAINING", "VERIFYING",
]);
const STOPPABLE_STATES = new Set(["STARTING", "RECEIVER_READY", "RUNNING"]);
const NORMAL_STATES = [
  "CONFIGURED", "STARTING", "RECEIVER_READY", "RUNNING", "STOPPING", "DRAINING", "VERIFYING", "COMPLETED",
];
const ABNORMAL_TERMINAL_STATES = new Set(["FAILED", "INTERRUPTED"]);

const elements = {};
let selectedRunId = null;
let selectedStatus = null;
let pollTimer = null;

function byId(id) {
  return document.getElementById(id);
}

function assignElements() {
  [
    "api-health-dot", "api-health", "refresh-runs", "run-list", "new-run", "notice",
    "configure-panel", "run-form", "monitor-panel", "monitor-title", "run-detail",
    "state-badge", "last-update", "state-rail", "primary-action-title", "primary-action-copy",
    "start-run", "stop-run", "controller-health", "controller-detail", "eicrecon-health",
    "eicrecon-detail", "collector-health", "collector-detail", "processed-events",
    "event-target", "receiver-status", "receiver-endpoint", "eos-status", "eos-detail",
    "root-status", "root-detail", "mille-status", "mille-detail", "sender-action",
    "sender-instruction", "wire-protocol", "payload-schema", "run-log", "stop-dialog",
    "stop-reason", "confirm-stop",
  ].forEach((id) => { elements[id] = byId(id); });
}

async function api(path, options = {}) {
  const request = {
    method: options.method || "GET",
    headers: { "Accept": "application/json" },
  };
  if (options.body !== undefined) {
    request.headers["Content-Type"] = "application/json";
    request.body = JSON.stringify(options.body);
  }
  const response = await fetch(`${API}${path}`, request);
  let payload = null;
  try {
    payload = await response.json();
  } catch (_error) {
    payload = {};
  }
  if (!response.ok) {
    const message = payload.message || payload.error || `${response.status} ${response.statusText}`;
    throw new Error(message);
  }
  return payload;
}

function showNotice(message, kind = "") {
  elements.notice.textContent = message;
  elements.notice.className = `notice ${kind}`.trim();
  elements.notice.hidden = false;
}

function clearNotice() {
  elements.notice.hidden = true;
  elements.notice.textContent = "";
}

function unwrapStatus(value) {
  if (!value || typeof value !== "object") return {};
  return value.run || value.status || value;
}

function stateOf(status) {
  const value = status.state || status.status || "CONFIGURED";
  return String(value).toUpperCase();
}

function formatBoolean(value, yes, no) {
  return value === true ? yes : no;
}

function numberOrZero(value) {
  const parsed = Number(value);
  return Number.isFinite(parsed) && parsed >= 0 ? parsed : 0;
}

function processRecord(status, name) {
  const processes = status.process_health || status.processes || {};
  if (name === "controller") return processes.controller || processes.run_controller || {};
  return processes[name] || {};
}

function describeProcess(record) {
  if (record.alive === true || record.healthy === true) {
    return ["Healthy", record.pid ? `PID ${record.pid}` : "Process is alive"];
  }
  if (record.exit_code !== undefined && record.exit_code !== null) {
    const code = Number(record.exit_code);
    return [code === 0 ? "Exited cleanly" : "Exited", `Exit code ${record.exit_code}`];
  }
  if (record.started === false || Object.keys(record).length === 0) {
    return ["Not started", "No process receipt"];
  }
  return ["Not running", record.pid ? `Last PID ${record.pid}` : "No live process"];
}

function setText(id, value) {
  elements[id].textContent = value === undefined || value === null || value === "" ? "—" : String(value);
}

function renderStateRail(state) {
  const activeIndex = NORMAL_STATES.indexOf(state);
  elements["state-rail"].querySelectorAll("li").forEach((item) => {
    const index = NORMAL_STATES.indexOf(item.dataset.state);
    item.classList.toggle("active", item.dataset.state === state);
    item.classList.toggle(
      "complete",
      !ABNORMAL_TERMINAL_STATES.has(state)
        && activeIndex >= 0 && index >= 0 && index < activeIndex,
    );
  });
}

function renderRunList(runs) {
  const list = elements["run-list"];
  list.replaceChildren();
  if (!runs.length) {
    const empty = document.createElement("p");
    empty.className = "run-list-empty";
    empty.textContent = "No configured receiver runs";
    list.append(empty);
    return;
  }
  runs.forEach((entry) => {
    const status = unwrapStatus(entry);
    const runId = status.run_id || entry.run_id;
    if (!runId) return;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "run-item";
    button.classList.toggle("selected", runId === selectedRunId);
    button.dataset.runId = runId;
    const name = document.createElement("strong");
    name.textContent = runId;
    const state = document.createElement("span");
    state.textContent = stateOf(status).replaceAll("_", " ");
    button.append(name, state);
    button.addEventListener("click", () => selectRun(runId));
    list.append(button);
  });
}

function renderStatus(status) {
  selectedStatus = status;
  const state = stateOf(status);
  const receiver = status.receiver || {};
  const input = status.input || status.progress || status.events || {};
  const output = status.output || {};
  const collector = status.collector || status.mille_collector || status.mille || {};
  const stop = status.stop || {};
  const controller = processRecord(status, "controller");
  const eicrecon = processRecord(status, "eicrecon");
  const collectorProcess = processRecord(status, "mille_collector");
  const root = output.root || status.root_output || {};
  const mille = output.mille || output.mille_batch || status.mille || {};
  const processed = numberOrZero(
    input.processed_events ?? input.processed ?? input.data_messages_emitted ?? status.processed_events,
  );
  const target = numberOrZero(
    status.accepted_tracks_per_batch ?? status.expected_events ?? input.expected_events ?? input.expected,
  );

  setText("monitor-title", status.run_id || selectedRunId);
  setText("run-detail", status.message || status.state_detail || "Durable receiver-run status");
  setText("state-badge", state);
  elements["state-badge"].dataset.state = state;
  setText("last-update", `Updated ${new Date().toLocaleTimeString()}`);
  renderStateRail(state);

  const [controllerHealth, controllerDetail] = describeProcess(controller);
  const [eicreconHealth, eicreconDetail] = describeProcess(eicrecon);
  const [collectorHealth, collectorDetail] = describeProcess(collectorProcess);
  setText("controller-health", controllerHealth);
  setText("controller-detail", controllerDetail);
  setText("eicrecon-health", eicreconHealth);
  setText("eicrecon-detail", eicreconDetail);
  setText("collector-health", collectorHealth);
  const collectorState = collector.endpoint || collector.batch_status || collector.status;
  setText("collector-detail", collectorState ? `${collectorState} · ${collectorDetail}` : collectorDetail);

  setText("processed-events", processed.toLocaleString());
  setText("event-target", target > 0 ? `Exact target ${target.toLocaleString()}` : "Exact target unavailable");
  setText("receiver-status", receiver.ready === true || status.receiver_ready === true ? "Ready" : "Not ready");
  setText("receiver-endpoint", receiver.connect_endpoint || receiver.advertised_endpoint || "No endpoint receipt");
  const eosReceived = input.eos_received === true || status.eos_received === true || input.eos_sequence !== undefined && input.eos_sequence !== null;
  setText("eos-status", formatBoolean(eosReceived, "Received", "Waiting"));
  setText("eos-detail", eosReceived ? `Sequence ${input.eos_sequence ?? processed}` : "Final EOS is authoritative");
  setText("root-status", root.status || (root.sealed ? "Sealed" : "Not complete"));
  setText("root-detail", root.path || root.partial_path || "No ROOT output receipt");
  setText("mille-status", mille.status || (mille.sealed ? "Sealed" : collector.batch_status || "Not complete"));
  const batchDetail = mille.path || mille.batch_id || collector.batch_id
    || (mille.completed_batches !== undefined ? `${mille.completed_batches} completed batch(es)` : null);
  setText("mille-detail", batchDetail || "No durable batch receipt");

  setText("wire-protocol", receiver.protocol || "ack-v3");
  const schema = receiver.payload_encoding
    ? `${receiver.payload_encoding} · wire v${receiver.timeframe_wire_schema_version ?? "?"}`
      + ` · EventHeader v${receiver.event_header_podio_schema_version ?? "?"}`
      + ` · RawTrackerHit v${receiver.raw_tracker_hit_podio_schema_version ?? "?"}`
    : "Pending ready receipt";
  setText("payload-schema", schema);
  setText("run-log", controller.log || status.controller_log || "operator/controller-worker.log");

  elements["start-run"].disabled = state !== "CONFIGURED";
  elements["stop-run"].disabled = !STOPPABLE_STATES.has(state);
  if (state === "CONFIGURED") {
    setText("primary-action-title", "Ready to start");
    setText("primary-action-copy", "The Collector and EICrecon Receiver start before the external Sender.");
  } else if (state === "RECEIVER_READY") {
    setText("primary-action-title", "Receiver is ready");
    setText("primary-action-copy", "The external Sender may connect to the advertised endpoint.");
  } else if (state === "STOPPING") {
    setText("primary-action-title", stop.overdue ? "Stop request is overdue" : "Waiting for external Sender");
    setText("primary-action-copy", "No signal was sent. The run remains alive until the final EOS arrives.");
  } else if (state === "DRAINING") {
    setText("primary-action-title", "EOS received; draining");
    setText("primary-action-copy", "JANA, ROOT and the Mille Collector are closing naturally.");
  } else if (state === "VERIFYING") {
    setText("primary-action-title", "Verifying durable outputs");
    setText("primary-action-copy", "ROOT, event identity, Mille equations and Batch receipts are being checked.");
  } else if (state === "COMPLETED") {
    setText("primary-action-title", "Run completed");
    setText("primary-action-copy", "All configured output gates passed. Geometry remains inactive.");
  } else if (state === "FAILED" || state === "INTERRUPTED") {
    setText("primary-action-title", `Run ${state.toLowerCase()}`);
    setText("primary-action-copy", status.message || "Partial artifacts were retained for review.");
  } else {
    setText("primary-action-title", state.replaceAll("_", " "));
    setText("primary-action-copy", "Run Controller is supervising the independent DAQ process.");
  }

  elements["configure-panel"].hidden = true;
  elements["monitor-panel"].hidden = false;
}

async function renderSenderDirective() {
  if (!selectedRunId) return;
  try {
    const directive = await api(`/runs/${encodeURIComponent(selectedRunId)}/sender-directive`);
    const action = String(directive.action || directive.directive || "CONTINUE").toUpperCase();
    setText("sender-action", action);
    elements["sender-action"].classList.toggle("stop", action !== "CONTINUE");
    const instructions = directive.instructions || directive.coordination;
    if (Array.isArray(instructions)) {
      setText("sender-instruction", instructions.join(" · "));
    } else {
      const fallback = {
        WAIT_FOR_RECEIVER: "Do not send DATA yet. Wait until the Receiver has published its bound ready receipt.",
        CONTINUE: "Receiver ready: send only the exact configured stream and retain the final EOS contract.",
        STOP_AT_BATCH_BOUNDARY: "Finish the exact batch, stop new DATA, send one final EOS, and wait for its ACK.",
        RUN_CLOSED: "The Receiver has closed this stream. Do not send additional DATA or another EOS.",
      };
      setText("sender-instruction", directive.message || fallback[action] || "Follow the external Sender contract.");
    }
  } catch (error) {
    setText("sender-action", "UNAVAILABLE");
    elements["sender-action"].classList.add("stop");
    setText("sender-instruction", `Sender directive unavailable: ${error.message}`);
  }
}

async function loadRun(runId, quiet = false) {
  try {
    const payload = await api(`/runs/${encodeURIComponent(runId)}`);
    renderStatus(unwrapStatus(payload));
    await renderSenderDirective();
    if (!quiet) clearNotice();
  } catch (error) {
    if (!quiet) showNotice(`Cannot read run status: ${error.message}`, "error");
  }
}

async function loadRuns() {
  try {
    const payload = await api("/runs");
    const runs = Array.isArray(payload) ? payload : (payload.runs || []);
    renderRunList(runs);
    if (selectedRunId) {
      await loadRun(selectedRunId, true);
    }
  } catch (error) {
    showNotice(`Cannot list runs: ${error.message}`, "error");
  }
}

function schedulePolling() {
  window.clearTimeout(pollTimer);
  if (!selectedRunId) return;
  const delay = selectedStatus && ACTIVE_STATES.has(stateOf(selectedStatus)) ? POLL_INTERVAL_MS : 5000;
  pollTimer = window.setTimeout(async () => {
    await loadRuns();
    schedulePolling();
  }, delay);
}

async function selectRun(runId) {
  selectedRunId = runId;
  await loadRuns();
  await loadRun(runId);
  schedulePolling();
}

function showConfiguration() {
  selectedRunId = null;
  selectedStatus = null;
  window.clearTimeout(pollTimer);
  elements["configure-panel"].hidden = false;
  elements["monitor-panel"].hidden = true;
  clearNotice();
  loadRuns();
}

function configurationFromForm(form) {
  const data = new FormData(form);
  const expectedRunText = String(data.get("expected_run_number") || "").trim();
  const reconstruction = {
    geometry: String(data.get("geometry")),
    alignment_config: String(data.get("alignment_config")),
    threads: 1,
    chi2_cut: Number(data.get("chi2_cut")),
  };
  if (expectedRunText !== "") reconstruction.expected_run_number = Number(expectedRunText);
  return {
    schema: "telescope-receiver-run-v1",
    run_id: String(data.get("run_id")),
    build: String(data.get("build")),
    receiver: {
      protocol: "ack-v3",
      bind_endpoint: String(data.get("bind_endpoint")),
      advertised_endpoint: String(data.get("advertised_endpoint")),
      poll_timeout_ms: 250,
      startup_timeout_ms: 30000,
      finalization_timeout_ms: 60000,
      max_payload_bytes: 67108864,
      high_water_mark: 10,
    },
    reconstruction,
    mille: {
      accepted_tracks_per_batch: Number(data.get("accepted_tracks")),
      expected_batches: 1,
      expected_data_id: String(data.get("expected_data_id")),
      data_reuse_policy: "replay_frozen_events_across_geometry",
    },
    post_eos: {
      action: String(data.get("post_eos_action")),
      correction_index: 0,
      maximum_corrections: 1,
    },
  };
}

async function configureRun(event) {
  event.preventDefault();
  clearNotice();
  if (!elements["run-form"].reportValidity()) return;
  const configuration = configurationFromForm(elements["run-form"]);
  try {
    const payload = await api("/runs", { method: "POST", body: configuration });
    showNotice(`Run ${configuration.run_id} was configured and sealed.`, "success");
    selectedRunId = configuration.run_id;
    renderStatus(unwrapStatus(payload));
    await loadRuns();
    schedulePolling();
  } catch (error) {
    showNotice(`Configuration failed: ${error.message}`, "error");
  }
}

async function startRun() {
  if (!selectedRunId) return;
  elements["start-run"].disabled = true;
  clearNotice();
  try {
    const payload = await api(`/runs/${encodeURIComponent(selectedRunId)}/start`, {
      method: "POST",
      body: {},
    });
    showNotice("Detached Run Controller started. Closing this browser will not stop the DAQ job.", "success");
    renderStatus(unwrapStatus(payload));
    schedulePolling();
  } catch (error) {
    showNotice(`Start failed: ${error.message}`, "error");
    await loadRun(selectedRunId, true);
  }
}

function openStopDialog() {
  if (!selectedRunId || !STOPPABLE_STATES.has(stateOf(selectedStatus || {}))) return;
  elements["stop-reason"].value = "";
  elements["stop-dialog"].showModal();
  elements["stop-reason"].focus();
}

async function confirmStop(event) {
  event.preventDefault();
  const reason = elements["stop-reason"].value.trim();
  if (!reason) {
    elements["stop-reason"].reportValidity();
    return;
  }
  elements["confirm-stop"].disabled = true;
  try {
    await api(`/runs/${encodeURIComponent(selectedRunId)}/stop`, {
      method: "POST",
      body: { reason, sender_will_send_eos: true },
    });
    elements["stop-dialog"].close();
    showNotice("Graceful stop requested. No process signal was sent; waiting for the external Sender's final EOS.", "success");
    await loadRun(selectedRunId, true);
    await renderSenderDirective();
    schedulePolling();
  } catch (error) {
    showNotice(`Stop request failed: ${error.message}`, "error");
  } finally {
    elements["confirm-stop"].disabled = false;
  }
}

async function checkHealth() {
  try {
    const health = await api("/health");
    elements["api-health-dot"].className = "health-dot ok";
    setText("api-health", health.status === "ok" ? "Controller API ready" : "Controller API responding");
  } catch (error) {
    elements["api-health-dot"].className = "health-dot error";
    setText("api-health", `Controller unavailable: ${error.message}`);
  }
}

function bindEvents() {
  elements["refresh-runs"].addEventListener("click", loadRuns);
  elements["new-run"].addEventListener("click", showConfiguration);
  elements["run-form"].addEventListener("submit", configureRun);
  elements["start-run"].addEventListener("click", startRun);
  elements["stop-run"].addEventListener("click", openStopDialog);
  elements["confirm-stop"].addEventListener("click", confirmStop);
}

async function initialize() {
  assignElements();
  bindEvents();
  await checkHealth();
  await loadRuns();
  window.setInterval(checkHealth, 10000);
}

document.addEventListener("DOMContentLoaded", initialize);

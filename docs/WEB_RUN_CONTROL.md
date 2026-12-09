# Web Run Control API and GUI

The Web Run Control is a local, receiver-first operator interface layered on the
validated Phase 1 workflow. It does not run physics simulation, generate
misalignment, start a hardware readout, or own a ZeroMQ Sender. The controlled
boundary begins at the ZeroMQ Receiver and includes EICrecon, ROOT output, Mille
collection, output verification and the optional inactive Geometry candidate.

The implementation uses only the Python standard library and buildless HTML,
CSS and JavaScript. No Node.js, Flask or hosted service is required. It is kept
local because a hosted web worker cannot supervise local EICrecon processes or
the private raw-TCP data plane.

## Start the controller

Run the service inside the same EIC software container and repository checkout
used for reconstruction:

```bash
python3 -B -m calibration.run_control_api serve \
  --host 127.0.0.1 --port 8080
```

Open `http://127.0.0.1:8080/` in a browser. The browser is only a client. When
Start is selected, the API launches the existing
`python3 -B -m calibration.run_control start` supervisor in a new process
session and records its PID, command and log under the run's `operator/`
directory. Closing the tab or browser does not send a signal to that process.
If the API service is restarted, it reconstructs status from durable receipts;
it does not restart or take ownership of an already running DAQ process.

The default listener is loopback-only. Phase 1 has no user authentication,
authorization or TLS. Do not bind it to a public interface. Remote experiment
access requires a separately reviewed authenticated reverse proxy and private
network; the ZeroMQ endpoint must also remain private.

If the service runs inside a DAQ container and must bind a trusted private
control network, non-loopback binding requires an explicit acknowledgement:

```bash
python3 -B -m calibration.run_control_api serve \
  --host 0.0.0.0 --port 8080 --allow-remote
```

Limit the published port to the operator host or authenticated reverse proxy.
`--allow-remote` does not add authentication or TLS.

## State machine

The API exposes uppercase states. They are observations backed by process and
receipt evidence, not commands written by the browser.

```text
CONFIGURED
    │ Start
    ▼
STARTING ──────── failure/interruption ───────▶ FAILED / INTERRUPTED
    │ Collector ready, Receiver bound
    ▼
RECEIVER_READY
    │ first DATA emitted as a JEvent
    ▼
RUNNING
    │ graceful Stop request       │ natural external EOS
    ▼                             │
STOPPING ── final external EOS ───┘
    │
    ▼
DRAINING
    │ EICrecon and Collector exit naturally
    ▼
VERIFYING
    │ ROOT/Mille/identity/seal gates
    ├─────────────────────────────▶ COMPLETED
    └─────────────────────────────▶ FAILED / INTERRUPTED
```

`RECEIVER_READY` means that the Receiver has actually bound. It is not proof
that a Sender is connected. `RUNNING` requires EventSource progress evidence.
`DRAINING` starts only after the authoritative input EOS receipt. `VERIFYING`
begins after the controlled child processes have exited naturally and before
the existing Phase 1 output checks publish a terminal receipt.

A Stop request is accepted in `STARTING`, `RECEIVER_READY`, or `RUNNING`.
It remains a request for the external Sender to finish the configured exact
Batch and send EOS; it never changes into a process signal.

Terminal receipt mapping is:

| API state | Durable evidence |
| --- | --- |
| `COMPLETED` | `completed.json`; all requested scientific and integrity gates passed |
| `FAILED` | `failure.json` or a rejected quality candidate; partial artifacts are retained |
| `INTERRUPTED` | `interrupted.json`; no successful DAQ completion is implied |

## Receiver-first operation

1. Use `calibration.run_control identify-input` to obtain the exact event count
   and canonical data ID for a Phase 1 replay.
2. Configure and seal a new run in the GUI. Configuration does not start a
   process.
3. Select Start. The detached controller starts the Mille Collector first and
   waits for its ready receipt, then starts EICrecon and its ZeroMQ Receiver.
4. Wait for `RECEIVER_READY` and use the displayed advertised endpoint and
   schema versions to configure the external Sender.
5. Start the external Sender from its own container or hardware system.
6. Monitor process health, EventSource event count, Receiver and Collector
   readiness, EOS, ROOT state and Mille Batch state.
7. A finite Sender may send EOS naturally. For an operator-requested Stop, use
   the coordination contract below.
8. Treat only `COMPLETED` plus a successful independent `verify` as a completed
   run. A transport EOS ACK alone is not downstream reconstruction completion.

## Graceful Stop contract

`POST /api/v1/runs/{run_id}/stop` is deliberately not a process termination
endpoint. It writes one immutable operator stop request and changes the external
Sender directive. It never calls `kill`, `killpg`, SIGTERM or SIGKILL.

The request requires an operator reason and explicit acknowledgement that the
external Sender will supply EOS:

```json
{
  "reason": "scheduled acquisition complete",
  "sender_will_send_eos": true
}
```

The external Sender must coordinate as follows:

1. Poll `GET /api/v1/runs/{run_id}/sender-directive` before starting a new
   acquisition unit, or receive the equivalent operator notification.
2. On `STOP_AT_BATCH_BOUNDARY`, do not create DATA beyond the configured exact
   Batch.
3. Finish the frozen DATA required for that Batch and wait for every ack-v3 DATA
   ACK. Do not discard an in-flight timeframe.
4. On the same stream ID, send exactly one empty EOS with the next sequence.
5. Wait for the matching EOS ACK before closing the Sender.
6. Use the Receiver's `source-eos.json`, not the Sender ACK alone, as the DAQ
   system's authoritative EOS evidence.

The API remains in `STOPPING` until EOS is observed. An overdue warning does not
escalate to a signal. If the Sender disappears without EOS, EICrecon continues
waiting; an operator must restore the Sender/EOS path or use a future, separately
designed emergency-interrupt procedure.

Phase 1 is one known stream and one exact Alignment Batch. A Stop therefore
means "finish this exact Batch and do not begin another", not "accept an
arbitrary partial Batch". Sending EOS before the configured event/data identity
is complete must not run Pede or publish a Geometry candidate. It ends as a
non-successful run with partial evidence retained.

The existing finite ROOT Sender does not poll this HTTP directive. It remains
valid: it sends its complete frozen stream and natural EOS. A future hardware or
continuous Sender must implement the directive polling contract explicitly and
remains an external process.

## API

All request and response bodies are JSON. The server has no CORS support, does
not execute an arbitrary command supplied by a client, limits request size and
derives run paths only from the validated run ID.

| Method and path | Purpose |
| --- | --- |
| `GET /api/v1/health` | API availability |
| `GET /api/v1/capabilities` | Implemented and intentionally disabled features |
| `GET /api/v1/runs` | List Phase 1 receiver runs and their derived states |
| `POST /api/v1/runs` | Validate and seal one existing Phase 1 configuration object |
| `GET /api/v1/runs/{run_id}` | Full state, process health, Receiver, output and Collector status |
| `POST /api/v1/runs/{run_id}/start` | Launch the independent existing supervisor once |
| `POST /api/v1/runs/{run_id}/stop` | Publish an idempotent graceful Stop request; send no signal |
| `GET /api/v1/runs/{run_id}/sender-directive` | `WAIT_FOR_RECEIVER`, `CONTINUE`, `STOP_AT_BATCH_BOUNDARY`, or `RUN_CLOSED` contract for the external Sender |

The GUI lists runs configured by this API, whose result directory name is the
validated `run_id`. Existing CLI runs remain valid and verifiable with the
Phase 1 CLI; they are not implicitly imported when their directory name differs
from their manifest `run_id`.

The status response distinguishes the controller worker, EICrecon and Mille
Collector process health. It also reports Receiver readiness and compatibility,
processed events, EOS sequence, ROOT partial/sealed state, Collector readiness
and durable Mille Batch evidence. File paths are diagnostics inside the DAQ
container; the API does not serve arbitrary result files.

## GUI scope

The first GUI provides configuration, run selection, Start, graceful Stop and
polling-based monitoring. The following controls are visible but disabled:

- continuous stream and Batch rollover;
- hot Geometry application;
- automatic multi-correction loop;
- force stop or emergency process kill.

Their disabled state is intentional. No GUI control may silently weaken exact
Batch identity, tracking validation, Mille equation validation, Pede gates or
Geometry activation policy.

## Test boundaries

Standard-library automated tests are labelled as mock API/GUI tests. They cover:

- state reduction for all defined states;
- detached process launch and the absence of browser-lifetime coupling;
- graceful Stop idempotency and the guarantee that Stop sends no process signal;
- run-ID/path and JSON request validation;
- API routes and static GUI delivery;
- disabled continuous/force/hot-Geometry controls.

These tests do not execute detector reconstruction and make no physics claim.
The real test remains the ACTS 47 container end-to-end run: start the Receiver
first, use an external container Sender, observe DATA and EOS, then require
`DRAINING → VERIFYING → COMPLETED` and independently verify ROOT, Mille, Batch
and seals. Mock success must never be reported as an EICrecon end-to-end result.

"""Build/send and receive/verify a finite TempTF session over ZeroMQ."""
import argparse
import hashlib
import json
from pathlib import Path
from uuid import uuid4

import zmq

from mosaixReplayer.opaque_replay import MAX_CHUNK, _receive, _send, _socket
from mosaixReplayer.temp_tf import SCHEMA, build_temp_tf, json_observations


def _encode(document):
    return (json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def _header(kind, session, sequence, length):
    return {"schema": SCHEMA, "kind": kind, "session": session,
            "sequence": sequence, "length": length}


READY = {"schema": SCHEMA, "kind": "ready"}


def send_session(document, endpoint, timeout_ms):
    payload = _encode(document)
    sha = hashlib.sha256(payload).hexdigest()
    session = uuid4().hex
    with zmq.Context() as context, _socket(context, timeout_ms) as socket:
        socket.bind(endpoint)
        if _receive(socket) != (READY, b""):
            raise ValueError("Invalid TempTF receiver handshake")
        count = 0
        for offset in range(0, len(payload), MAX_CHUNK):
            chunk = payload[offset:offset + MAX_CHUNK]
            _send(socket, _header("data", session, count, len(chunk)), chunk)
            count += 1
        _send(socket, _header("eos", session, count, 0))
        expected = _header("ack", session, count, 0) | {"sha256": sha}
        if _receive(socket) != (expected, b""):
            raise ValueError("Receiver reconstructed different TempTF contents")
    return sha


def receive_session(endpoint, output, timeout_ms):
    with zmq.Context() as context, _socket(context, timeout_ms) as socket:
        socket.connect(endpoint)
        _send(socket, READY)
        data = bytearray()
        sequence = 0
        session = None
        while True:
            header, payload = _receive(socket)
            if session is None:
                session = header.get("session")
                if not isinstance(session, str) or len(session) != 32:
                    raise ValueError("Invalid TempTF session ID")
            if header == _header("eos", session, sequence, 0) and not payload:
                break
            if header != _header("data", session, sequence, len(payload)) or not payload:
                raise ValueError("Invalid TempTF payload or sequence")
            data.extend(payload)
            sequence += 1

        document = json.loads(data)
        if not isinstance(document, dict) or document.get("schema") != SCHEMA:
            raise ValueError("Invalid TempTF document")
        encoded = _encode(document)
        if encoded != data:
            raise ValueError("Noncanonical TempTF payload")
        with output.open("xb") as stream:
            stream.write(encoded)
        sha = hashlib.sha256(encoded).hexdigest()
        _send(socket, _header("ack", session, sequence, 0) | {"sha256": sha})
    return document, sha


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    sender = commands.add_parser("send")
    sender.add_argument("--input", type=Path, required=True, help="Observed JSONL or replay .raw directory")
    sender.add_argument("--acquisition", type=Path, required=True, help="Public acquisition JSON or export manifest")
    sender.add_argument("--clock-tolerance-ppm", type=int, default=1000)
    sender.add_argument("--before-send", type=Path, help="Save the built TempTF document for comparison")
    receiver = commands.add_parser("receive")
    receiver.add_argument("--output", type=Path, required=True)
    for command in (sender, receiver):
        command.add_argument("--endpoint", default="tcp://127.0.0.1:5567")
        command.add_argument("--timeout-ms", type=int, default=10000)
    args = parser.parse_args()
    if args.timeout_ms <= 0:
        parser.error("timeout must be positive")
    try:
        if args.command == "send":
            acquisition = json.loads(args.acquisition.read_text())
            acquisition = acquisition.get("acquisition", acquisition)
            document = build_temp_tf(json_observations(args.input), acquisition,
                                     tolerance_ppm=args.clock_tolerance_ppm)
            if args.before_send:
                with args.before_send.open("xb") as stream:
                    stream.write(_encode(document))
            sha = send_session(document, args.endpoint, args.timeout_ms)
        else:
            document, sha = receive_session(args.endpoint, args.output, args.timeout_ms)
        print(f"{len(document['frames'])} TempTFs, SHA-256 {sha}")
    except (OSError, TypeError, KeyError, ValueError, zmq.ZMQError) as error:
        parser.exit(1, f"TempTF: {error}\n")


if __name__ == "__main__":
    main()

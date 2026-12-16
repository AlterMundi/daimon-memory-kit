"""Opt-in resident Model2Vec encoder served over a private Unix socket.

Loading a large Model2Vec model costs seconds of CPU in every new process,
while the sqlite search that follows takes milliseconds. This module keeps one
configured model loaded and encodes for local clients of the same user.

Server: ``python3 scripts/model2vec_resident.py serve --model NAME``.
Client: ``memoryctl.embed_texts_model2vec`` uses ``encode_remote`` when
``HMK_MODEL2VEC_SOCKET`` names a live socket, and otherwise loads the model in
process exactly as before.

Protocol: one request per connection. Each message is a 4-byte big-endian
length followed by that many bytes of UTF-8 JSON.
  request  {"op": "encode", "model": str, "texts": [str, ...]}
           {"op": "info"}
  response {"vectors": [[float, ...], ...]} | {"model": str} | {"error": code}

The server never listens on a network address and never logs texts or vectors.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import socket
import socketserver
import stat
import struct
import sys
import threading
import time

SOCKET_ENV = "HMK_MODEL2VEC_SOCKET"
TIMEOUT_ENV = "HMK_MODEL2VEC_SOCKET_TIMEOUT"
MODEL_ENV = "HMK_MODEL2VEC_MODEL"
DEFAULT_SOCKET_NAME = "dmk-model2vec/encoder.sock"
DEFAULT_CLIENT_TIMEOUT = 5.0
SERVER_IO_TIMEOUT = 10.0
MAX_TEXTS = 256
MAX_REQUEST_BYTES = 1 << 20  # 1 MiB of request JSON
MAX_RESPONSE_BYTES = 64 << 20
HEADER = struct.Struct(">I")


class ResidentUnavailable(RuntimeError):
    """The resident encoder could not serve this request; encode in process."""


class ProtocolError(ValueError):
    pass


def default_socket_path():
    configured = (os.environ.get(SOCKET_ENV) or "").strip()
    if configured:
        return Path(configured)
    runtime = (os.environ.get("XDG_RUNTIME_DIR") or "").strip()
    if not runtime:
        raise SystemExit(f"set {SOCKET_ENV} or XDG_RUNTIME_DIR for the resident socket")
    return Path(runtime) / DEFAULT_SOCKET_NAME


def to_vectors(rows):
    # Same conversion as the in-process path in memoryctl.
    return [list(map(float, row.tolist())) for row in rows]


def _recv_exact(sock, size):
    chunks = []
    remaining = size
    while remaining:
        chunk = sock.recv(min(remaining, 1 << 16))
        if not chunk:
            raise ProtocolError("connection closed")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def send_message(sock, payload):
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    sock.sendall(HEADER.pack(len(body)) + body)


def recv_message(sock, limit):
    (size,) = HEADER.unpack(_recv_exact(sock, HEADER.size))
    if size > limit:
        raise ProtocolError("message_too_large")
    try:
        return json.loads(_recv_exact(sock, size).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError("invalid_json") from exc


# --- client -----------------------------------------------------------------

def client_timeout(value=None):
    raw = value if value is not None else os.environ.get(TIMEOUT_ENV)
    try:
        timeout = float(raw) if raw not in (None, "") else DEFAULT_CLIENT_TIMEOUT
    except (TypeError, ValueError):
        return DEFAULT_CLIENT_TIMEOUT
    return timeout if timeout > 0 else DEFAULT_CLIENT_TIMEOUT


def _request(socket_path, payload, timeout):
    path = Path(socket_path)
    try:
        info = path.stat()
    except OSError as exc:
        raise ResidentUnavailable("socket_missing") from exc
    # Only trust a socket owned by this user; another user's socket could
    # receive private texts or return foreign vectors.
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
        raise ResidentUnavailable("socket_untrusted")
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        sock.connect(str(path))
        send_message(sock, payload)
        response = recv_message(sock, MAX_RESPONSE_BYTES)
    except (OSError, ProtocolError, struct.error) as exc:
        raise ResidentUnavailable(type(exc).__name__) from exc
    finally:
        sock.close()
    if not isinstance(response, dict):
        raise ResidentUnavailable("invalid_response")
    if "error" in response:
        raise ResidentUnavailable(str(response.get("error"))[:64])
    return response


def encode_remote(socket_path, model, texts, *, timeout=None):
    """Encode through the resident server or raise ResidentUnavailable."""
    texts = list(texts)
    if len(texts) > MAX_TEXTS or not all(isinstance(text, str) for text in texts):
        raise ResidentUnavailable("request_out_of_bounds")
    payload = {"op": "encode", "model": model, "texts": texts}
    if len(json.dumps(payload, separators=(",", ":")).encode("utf-8")) > MAX_REQUEST_BYTES:
        raise ResidentUnavailable("request_out_of_bounds")
    response = _request(socket_path, payload, client_timeout(timeout))
    vectors = response.get("vectors")
    if response.get("model") != model or not isinstance(vectors, list) or len(vectors) != len(texts):
        raise ResidentUnavailable("invalid_response")
    width = None
    for row in vectors:
        if not isinstance(row, list) or (width is not None and len(row) != width):
            raise ResidentUnavailable("invalid_response")
        width = len(row)
        if not all(type(value) in (float, int) for value in row):
            raise ResidentUnavailable("invalid_response")
    return [list(map(float, row)) for row in vectors]


def info_remote(socket_path, *, timeout=None):
    return _request(socket_path, {"op": "info"}, client_timeout(timeout))


# --- server -----------------------------------------------------------------

class EncoderServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, socket_path, model_name, encoder, *, max_texts=MAX_TEXTS,
                 max_request_bytes=MAX_REQUEST_BYTES):
        self.model_name = model_name
        self.encoder = encoder
        self.max_texts = max_texts
        self.max_request_bytes = max_request_bytes
        self.encode_lock = threading.Lock()
        self.socket_path = Path(socket_path)
        prepare_socket_path(self.socket_path)
        previous = os.umask(0o177)
        try:
            super().__init__(str(self.socket_path), RequestHandler)
        finally:
            os.umask(previous)
        os.chmod(self.socket_path, 0o600)
        self.socket_inode = self.socket_path.stat().st_ino

    def answer(self, request):
        if not isinstance(request, dict):
            return {"error": "invalid_request"}
        op = request.get("op")
        if op == "info":
            return {"model": self.model_name}
        if op != "encode":
            return {"error": "unknown_op"}
        if request.get("model") != self.model_name:
            return {"error": "model_mismatch"}
        texts = request.get("texts")
        if not isinstance(texts, list) or not all(isinstance(text, str) for text in texts):
            return {"error": "invalid_request"}
        if len(texts) > self.max_texts:
            return {"error": "too_many_texts"}
        with self.encode_lock:
            rows = self.encoder.encode(texts, show_progress_bar=False)
        return {"model": self.model_name, "vectors": to_vectors(rows)}

    def remove_socket(self):
        try:
            if self.socket_path.stat().st_ino == self.socket_inode:
                self.socket_path.unlink()
        except OSError:
            pass


class RequestHandler(socketserver.BaseRequestHandler):
    def handle(self):
        server = self.server
        self.request.settimeout(SERVER_IO_TIMEOUT)
        try:
            request = recv_message(self.request, server.max_request_bytes)
        except ProtocolError as exc:
            reason = "request_too_large" if str(exc) == "message_too_large" else "invalid_request"
            log(f"rejected request: {reason}")
            self._reply({"error": reason})
            return
        except (OSError, struct.error):
            return
        try:
            response = server.answer(request)
        except Exception as exc:  # never echo request content
            log(f"encode failed: {type(exc).__name__}")
            response = {"error": "encode_failed"}
        if "error" in response:
            log(f"rejected request: {response['error']}")
        self._reply(response)

    def _reply(self, payload):
        try:
            send_message(self.request, payload)
        except OSError:
            pass


def prepare_socket_path(path):
    parent = path.parent
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = parent.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise SystemExit(f"{parent} must be owned by this user with mode 0700")
    if path.exists() or path.is_symlink():
        if not stat.S_ISSOCK(path.lstat().st_mode):
            raise SystemExit(f"{path} exists and is not a socket")
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            probe.settimeout(1.0)
            probe.connect(str(path))
        except OSError:
            path.unlink()  # stale socket from a previous run
        else:
            raise SystemExit(f"another resident encoder is serving {path}")
        finally:
            probe.close()


def log(message):
    print(f"model2vec-resident: {message}", file=sys.stderr, flush=True)


def sd_notify(state):
    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        return
    if address.startswith("@"):
        address = "\0" + address[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.connect(address)
            sock.sendall(state.encode("utf-8"))
    except OSError:
        pass


def load_static_model(model):
    from model2vec import StaticModel

    return StaticModel.from_pretrained(model)


def serve(args):
    model = (args.model or os.environ.get(MODEL_ENV) or "").strip()
    if not model:
        raise SystemExit(f"--model or {MODEL_ENV} is required")
    socket_path = Path(args.socket) if args.socket else default_socket_path()
    started = time.monotonic()
    encoder = load_static_model(model)
    log(f"loaded {model} in {time.monotonic() - started:.1f}s")
    server = EncoderServer(socket_path, model, encoder, max_texts=args.max_texts,
                           max_request_bytes=args.max_request_bytes)

    def stop(_signum, _frame):
        sd_notify("STOPPING=1")
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    log(f"serving {socket_path}")
    sd_notify("READY=1")
    try:
        server.serve_forever()
    finally:
        server.server_close()
        server.remove_socket()


def probe(args):
    socket_path = Path(args.socket) if args.socket else default_socket_path()
    started = time.monotonic()
    try:
        info = info_remote(socket_path)
    except ResidentUnavailable as exc:
        print(json.dumps({"ok": False, "socket": str(socket_path), "error": str(exc)}))
        return 1
    print(json.dumps({"ok": True, "socket": str(socket_path), "model": info.get("model"),
                      "seconds": round(time.monotonic() - started, 4)}))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    serve_parser = sub.add_parser("serve", help="load one model and serve encode requests")
    serve_parser.add_argument("--model", help=f"Model2Vec model id (default: ${MODEL_ENV})")
    serve_parser.add_argument("--socket", help=f"socket path (default: ${SOCKET_ENV} or "
                                               f"$XDG_RUNTIME_DIR/{DEFAULT_SOCKET_NAME})")
    serve_parser.add_argument("--max-texts", type=int, default=MAX_TEXTS)
    serve_parser.add_argument("--max-request-bytes", type=int, default=MAX_REQUEST_BYTES)
    probe_parser = sub.add_parser("probe", help="report the model served on the socket")
    probe_parser.add_argument("--socket")
    args = parser.parse_args(argv)
    if args.command == "serve":
        serve(args)
        return 0
    return probe(args)


if __name__ == "__main__":
    raise SystemExit(main())

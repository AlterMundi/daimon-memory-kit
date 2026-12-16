"""Resident Model2Vec encoder: protocol, fallback and socket permissions.

A fake StaticModel stands in for model2vec; no model or network is needed.
"""
from __future__ import annotations

from array import array
import importlib.util
import socket
import stat
import sys
import threading
import types
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import model2vec_resident as resident  # noqa: E402

MODEL = "fictional/static-model"


class FakeStaticModel:
    loads = []

    def __init__(self, name):
        self.name = name

    @classmethod
    def from_pretrained(cls, name):
        cls.loads.append(name)
        return cls(name)

    def encode(self, texts, show_progress_bar=False):
        # float32 rows with non-trivial binary expansions, like real vectors;
        # array('f').tolist() widens to Python floats as numpy rows do.
        rows = []
        for text in texts:
            seed = sum(text.encode("utf-8")) + len(text)
            rows.append(array("f", [seed / 7.0, -seed / 13.0, 1 / (seed + 3.0)]))
        return rows


@pytest.fixture
def fake_model2vec(monkeypatch):
    FakeStaticModel.loads = []
    module = types.ModuleType("model2vec")
    module.StaticModel = FakeStaticModel
    monkeypatch.setitem(sys.modules, "model2vec", module)
    return FakeStaticModel


@pytest.fixture
def socket_dir():
    # AF_UNIX paths are limited to ~108 bytes; pytest tmp paths can exceed it.
    import tempfile

    with tempfile.TemporaryDirectory(prefix="m2v-") as base:
        yield Path(base) / "run"


@pytest.fixture
def server(socket_dir, fake_model2vec):
    instance = resident.EncoderServer(
        socket_dir / "encoder.sock", MODEL, FakeStaticModel(MODEL), max_texts=4, max_request_bytes=4096
    )
    thread = threading.Thread(target=instance.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    yield instance
    instance.shutdown()
    instance.server_close()
    instance.remove_socket()
    thread.join(timeout=2)


@pytest.fixture
def memoryctl(monkeypatch, tmp_path):
    monkeypatch.setenv("HMK_ENV_FILE", str(tmp_path / "absent.env"))
    monkeypatch.delenv("HMK_MODEL2VEC_SOCKET", raising=False)
    name = "memoryctl_model2vec_resident_under_test"
    sys.modules.pop(name, None)
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / "memoryctl.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    yield module
    sys.modules.pop(name, None)


TEXTS = ["encuadernación artesanal", "la luna", ""]


def test_round_trip_matches_in_process_vectors(server, memoryctl, monkeypatch):
    expected = memoryctl.embed_texts_model2vec(TEXTS, model=MODEL)
    assert FakeStaticModel.loads == [MODEL]
    memoryctl.MODEL2VEC_CACHE.clear()
    FakeStaticModel.loads = []

    monkeypatch.setenv("HMK_MODEL2VEC_SOCKET", str(server.socket_path))
    remote = memoryctl.embed_texts_model2vec(TEXTS, model=MODEL)

    assert remote == expected
    assert all(type(value) is float for row in remote for value in row)
    assert FakeStaticModel.loads == []  # served without loading in process


def test_model_mismatch_is_rejected_and_client_falls_back(server, memoryctl, monkeypatch):
    with pytest.raises(resident.ResidentUnavailable, match="model_mismatch"):
        resident.encode_remote(server.socket_path, "fictional/other-model", TEXTS)

    monkeypatch.setenv("HMK_MODEL2VEC_SOCKET", str(server.socket_path))
    vectors = memoryctl.embed_texts_model2vec(TEXTS, model="fictional/other-model")
    assert FakeStaticModel.loads == ["fictional/other-model"]
    assert vectors == resident.to_vectors(FakeStaticModel("x").encode(TEXTS))


@pytest.mark.parametrize("kind", ["missing", "dead", "regular_file"])
def test_unusable_socket_falls_back_in_process(kind, socket_dir, memoryctl, fake_model2vec, monkeypatch):
    socket_dir.mkdir(mode=0o700)
    path = socket_dir / "encoder.sock"
    if kind == "dead":
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(path))
        listener.close()  # socket file remains, nobody listens
    elif kind == "regular_file":
        path.write_text("")
    monkeypatch.setenv("HMK_MODEL2VEC_SOCKET", str(path))

    vectors = memoryctl.embed_texts_model2vec(TEXTS, model=MODEL)

    assert FakeStaticModel.loads == [MODEL]
    assert vectors == resident.to_vectors(FakeStaticModel(MODEL).encode(TEXTS))


def test_silent_server_times_out_and_falls_back(socket_dir, memoryctl, fake_model2vec, monkeypatch):
    socket_dir.mkdir(mode=0o700)
    path = socket_dir / "encoder.sock"
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(path))
    listener.listen(1)
    try:
        monkeypatch.setenv("HMK_MODEL2VEC_SOCKET", str(path))
        monkeypatch.setenv("HMK_MODEL2VEC_SOCKET_TIMEOUT", "0.2")
        vectors = memoryctl.embed_texts_model2vec(TEXTS, model=MODEL)
    finally:
        listener.close()
    assert FakeStaticModel.loads == [MODEL]
    assert len(vectors) == len(TEXTS)


def test_oversized_requests_are_rejected(server):
    with pytest.raises(resident.ResidentUnavailable, match="too_many_texts"):
        resident.encode_remote(server.socket_path, MODEL, ["a"] * 5)
    with pytest.raises(resident.ResidentUnavailable):
        resident.encode_remote(server.socket_path, MODEL, ["x" * 5000])
    # The client refuses to send beyond its own bound at all.
    with pytest.raises(resident.ResidentUnavailable, match="request_out_of_bounds"):
        resident.encode_remote(server.socket_path, MODEL, ["a"] * (resident.MAX_TEXTS + 1))
    # The server keeps serving after rejections.
    assert len(resident.encode_remote(server.socket_path, MODEL, ["ok"])) == 1


def test_server_rejects_oversized_frame_before_reading_body(server):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(2)
        sock.connect(str(server.socket_path))
        sock.sendall(resident.HEADER.pack(10_000_000))
        assert resident.recv_message(sock, 1024) == {"error": "request_too_large"}


def test_socket_and_parent_are_private(server):
    assert stat.S_IMODE(server.socket_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(server.socket_path.parent.stat().st_mode) == 0o700
    assert stat.S_ISSOCK(server.socket_path.stat().st_mode)


def test_shared_parent_directory_is_refused(socket_dir, fake_model2vec):
    socket_dir.mkdir(mode=0o755)
    socket_dir.chmod(0o755)
    with pytest.raises(SystemExit, match="0700"):
        resident.EncoderServer(socket_dir / "encoder.sock", MODEL, FakeStaticModel(MODEL))


def test_info_and_stale_socket_replacement(socket_dir, fake_model2vec):
    socket_dir.mkdir(mode=0o700)
    path = socket_dir / "encoder.sock"
    stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stale.bind(str(path))
    stale.close()
    instance = resident.EncoderServer(path, MODEL, FakeStaticModel(MODEL))
    thread = threading.Thread(target=instance.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        assert resident.info_remote(path) == {"model": MODEL}
        with pytest.raises(SystemExit, match="another resident"):
            resident.EncoderServer(path, MODEL, FakeStaticModel(MODEL))
    finally:
        instance.shutdown()
        instance.server_close()
        instance.remove_socket()
        thread.join(timeout=2)
    assert not path.exists()

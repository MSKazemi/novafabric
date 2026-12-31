"""Offline assurance gates for the experimental Ray adapters. Ray is not needed."""
from __future__ import annotations

import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.adapters import _capsule
from novafabric.adapters.ray_core import capture_task, new_invocation
from novafabric.adapters.ray_serve import capture_request, flush
from novafabric.adapters.ray_train import capture_train_worker, record_checkpoint
from novafabric.capture import finalize
from novafabric.cli.main import app
from novafabric.evidence import ray_attempts
from novafabric.evidence.ray_attempts import aggregate_ray_attempts

# Built from two pieces so that no key literal is in the source.
_KEY = "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6"
_PASSWORD = "hunter2" + "-plainvalue-zz"


def _stored(store: Path) -> bytes:
    return b"".join(p.read_bytes() for p in store.rglob("*") if p.is_file())


@pytest.mark.parametrize("level", ["standard", "forensic"])
def test_task_secrets_do_not_reach_a_capsule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, level: str
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    # What ``runtime_env={"env_vars": ...}`` looks like inside the worker.
    monkeypatch.setenv("OPENAI_API_KEY", _KEY)
    monkeypatch.setenv("DB_PASSWORD", _PASSWORD)

    @capture_task("echo", data_dir=tmp_path)
    def echo(value: str) -> str:
        return value

    @capture_task("fail", data_dir=tmp_path)
    def fail(value: str) -> None:
        raise RuntimeError(f"rejected key {value}")

    assert echo(_PASSWORD, nova_context=new_invocation()) == _PASSWORD
    with pytest.raises(RuntimeError, match=_KEY):
        fail(_KEY, nova_context=new_invocation())
    assert len(list(tmp_path.glob("*/capsule.yaml"))) == 2
    stored = _stored(tmp_path)
    assert _KEY.encode() not in stored
    assert _PASSWORD.encode() not in stored


def test_a_secret_model_id_in_a_serve_request_is_masked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context = SimpleNamespace(app_name="a", deployment="d", replica_tag="r")
    serve = SimpleNamespace(
        get_replica_context=lambda: context, get_multiplexed_model_id=lambda: _KEY
    )
    monkeypatch.setitem(sys.modules, "ray.serve", serve)

    @capture_request("chat", data_dir=tmp_path)
    def handle() -> int:
        return 1

    handle()
    assert flush(60)
    assert len(list(tmp_path.glob("*/capsule.yaml"))) == 1
    assert _KEY.encode() not in _stored(tmp_path)


def test_a_bad_ref_keeps_the_digest_and_queries_are_removed(tmp_path: Path) -> None:
    weights = tmp_path / "model.pt"
    weights.write_bytes(b"weights")

    @capture_train_worker("train", data_dir=tmp_path / "store")
    def loop() -> None:
        record_checkpoint(weights, ref="http://[bad")
        record_checkpoint(ref=f"file:///ck/m.pt?pw={_PASSWORD}#x")
        record_checkpoint(ref=f"//user:{_PASSWORD}@host/m.pt?pw={_PASSWORD}")

    loop()
    (path,) = (tmp_path / "store").glob("*/capsule.yaml")
    facet = yaml.safe_load(path.read_text())["extensions"]["io.novafabric.ray_train"]
    bad, local, relative = facet["checkpoints"]
    assert bad["digest_source"] == "verified"
    assert "ref" not in bad and bad["ref_rejected"] == "not a parsable URL"
    assert local == {"ref": "file:///ck/m.pt"}
    assert relative == {"ref": "//host/m.pt"}
    assert _PASSWORD.encode() not in _stored(tmp_path / "store")


def test_an_attempt_whose_capture_failed_is_never_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(**_kwargs: object) -> None:
        raise OSError("disk full")

    capsules = tmp_path / "capsules"  # the failure is also counted in the home, under tmp_path

    @capture_task("lossy", data_dir=capsules)
    def lossy() -> int:
        return 7

    context = new_invocation()
    monkeypatch.setattr(_capsule, "capture_environment", broken)
    assert lossy(nova_context=context) == 7  # capture failure never fails the task

    report = aggregate_ray_attempts(
        capsules.iterdir(), expected_logical_ids=[context.logical_id]
    )
    assert [(r.reason, r.logical_id) for r in report.rejected] == [
        ("incomplete_capture", context.logical_id)
    ]
    assert report.completeness == "partial"
    assert ray_attempts.FINALIZATION_ERROR_KEY == finalize.FINALIZATION_ERROR_KEY
    assert report.missing_logical_ids == [context.logical_id]


def test_a_secret_across_the_cut_of_a_long_model_id_is_not_stored_in_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The model id comes from the caller, and a long one is cut to 256 characters.
    model_id = "m " * 118 + _KEY
    context = SimpleNamespace(app_name="a", deployment="d", replica_tag="r")
    serve = SimpleNamespace(
        get_replica_context=lambda: context, get_multiplexed_model_id=lambda: model_id
    )
    monkeypatch.setitem(sys.modules, "ray.serve", serve)

    @capture_request("chat", data_dir=tmp_path)
    def handle() -> int:
        return 1

    handle()
    assert flush(60)
    (path,) = tmp_path.glob("*/capsule.yaml")
    stored = yaml.safe_load(path.read_text())["extensions"]["io.novafabric.ray_serve"]
    assert len(stored["multiplexed_model_id"]) <= 256
    assert _KEY[:12].encode() not in _stored(tmp_path)


def test_a_secret_across_the_cut_of_a_long_train_reference_is_not_stored_in_part(
    tmp_path: Path,
) -> None:
    # A reference is cut to 512 characters.
    @capture_train_worker("train", data_dir=tmp_path)
    def loop() -> None:
        record_checkpoint(ref="ck " * 165 + _KEY)

    loop()
    (path,) = tmp_path.glob("*/capsule.yaml")
    (entry,) = yaml.safe_load(path.read_text())["extensions"]["io.novafabric.ray_train"][
        "checkpoints"
    ]
    assert len(entry["ref"]) <= 512
    assert _KEY[:12].encode() not in _stored(tmp_path)


@pytest.mark.parametrize(
    ("mode", "exit_code", "answer"),
    [
        ("forensic", 0, "Replay written"),
        ("semantic", 0, "nothing to compare"),
        ("exact", 1, "records no command"),
        ("mocked", 1, "records no command"),
        ("intervention", 1, "out of range"),
    ],
)
def test_no_replay_mode_runs_a_captured_ray_task_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, exit_code: int, answer: str
) -> None:
    effects: list[str] = []  # stands for whatever the task does to the outside world

    @capture_task("charge", data_dir=tmp_path / "store")
    def charge() -> None:
        effects.append("charged")

    charge(nova_context=new_invocation())
    (manifest,) = (tmp_path / "store").glob("*/capsule.yaml")
    # Not a program: a label that says which function was captured.
    assert yaml.safe_load(manifest.read_text(encoding="utf-8"))["command"] == ["@ray:charge"]
    before = _stored(tmp_path / "store")
    spec = tmp_path / "intervention.yaml"
    spec.write_text("target: {event_index: 0}\nreplace_model_response: {text: other}\n")

    reached: list[str] = []

    def refused(*args: object, **_: object) -> None:
        reached.append(repr(args))
        raise OSError("refused by the test")

    monkeypatch.setattr(socket.socket, "connect", refused)
    monkeypatch.setattr(socket, "getaddrinfo", refused)
    monkeypatch.setattr(subprocess, "Popen", refused)

    extra = ["--intervention-file", str(spec)] if mode == "intervention" else []
    result = CliRunner().invoke(app, ["replay", str(manifest.parent), "--mode", mode, *extra])

    assert (result.exit_code, reached, effects) == (exit_code, [], ["charged"]), result.output
    assert answer in " ".join(result.output.split())
    assert _stored(tmp_path / "store") == before


def test_a_ray_capture_reaches_for_no_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The adapters write files only: a collector or server outage cannot lose Ray evidence."""
    reached: list[str] = []

    def refused(*args: object, **_: object) -> None:
        reached.append(repr(args))
        raise OSError("refused by the test")

    for name in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, name, refused)
    monkeypatch.setattr(socket, "getaddrinfo", refused)
    # An endpoint somebody configured for other capture paths changes nothing here.
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector.invalid:4318")

    @capture_task("task", data_dir=tmp_path)
    def task() -> int:
        return 1

    @capture_request("request", data_dir=tmp_path)
    def request() -> int:
        return 2

    @capture_train_worker("train", data_dir=tmp_path)
    def loop() -> int:
        return 3

    assert (task(nova_context=new_invocation()), request(), loop()) == (1, 2, 3)
    assert flush(60)
    assert len(list(tmp_path.glob("*/capsule.yaml"))) == 3
    assert reached == []

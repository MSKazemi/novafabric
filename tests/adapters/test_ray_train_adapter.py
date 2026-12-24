"""``novafabric.adapters.ray_train`` (experimental), against a fake ``ray.train``."""
from __future__ import annotations

import hashlib
import inspect
import json
import os
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import jsonschema
import pytest
import yaml

from novafabric.adapters import ray_train
from novafabric.adapters.ray_core import capture_task
from novafabric.adapters.ray_train import (
    EXTENSION_KEY,
    capture_train_worker,
    record_checkpoint,
)
from novafabric.capture.hooks import ConcurrentCaptureRefused
from novafabric.replay._errors import ReplayDivergenceError

_SCHEMA = (
    Path(__file__).resolve().parents[2]
    / "src" / "novafabric" / "schemas" / "run-capsule.schema.json"
)


def _manifest(store: Path) -> dict[str, Any]:
    (path,) = store.glob("*/capsule.yaml")
    manifest = yaml.safe_load(path.read_text())
    jsonschema.validate(manifest, json.loads(_SCHEMA.read_text()))
    return manifest


def _fake_ray(monkeypatch: pytest.MonkeyPatch, **values: Any) -> None:
    context = SimpleNamespace(**{f"get_{k}": (lambda v=v: v) for k, v in values.items()})
    module = ModuleType("ray.train")
    module.get_context = lambda: context  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "ray", ModuleType("ray"))
    monkeypatch.setitem(sys.modules, "ray.train", module)


def _sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _run(store: Path, **kwargs: Any) -> dict[str, Any] | None:
    """One captured worker that records one checkpoint; the entry it returned."""

    @capture_train_worker("train", data_dir=store)
    def loop() -> dict[str, Any] | None:
        return record_checkpoint(**kwargs)

    return loop()


def test_a_worker_writes_rank_size_and_a_verified_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_ray(monkeypatch, world_rank=1, world_size=2, local_rank=0, node_rank=1,
              experiment_name="exp")
    weights = tmp_path / "model.pt"
    weights.write_bytes(b"weights")

    @capture_train_worker("train", data_dir=tmp_path / "store")
    def loop(config: dict[str, int]) -> int:
        record_checkpoint(weights, ref="s3://user@bucket/run/model.pt?sig=x")
        return config["x"]

    assert list(inspect.signature(loop).parameters) == ["config"]
    assert loop({"x": 7}) == 7
    manifest = _manifest(tmp_path / "store")
    assert manifest["status"] == "success"
    facet = manifest["extensions"][EXTENSION_KEY]
    assert facet["worker"] == {
        "world_rank": 1, "world_size": 2, "local_rank": 0, "node_rank": 1,
        "experiment_name": "exp",
    }
    assert facet["checkpoints"] == [{
        "ref": "s3://bucket/run/model.pt", "name": "model.pt", "digest": _sha(b"weights"),
        "digest_source": "verified", "files": 1, "bytes": 7,
    }]


def test_a_directory_digest_follows_content_and_flags_a_wrong_claim(tmp_path: Path) -> None:
    checkpoint = tmp_path / "ckpt"
    (checkpoint / "sub").mkdir(parents=True)
    (checkpoint / "sub" / "a").write_bytes(b"1")
    claim = _sha(b"something else")
    first = _run(tmp_path / "one", path=checkpoint, digest=claim)
    (checkpoint / "sub" / "a").write_bytes(b"2")
    second = _run(tmp_path / "two", path=checkpoint)
    assert first is not None and second is not None
    assert first["digest_source"] == "verified"
    assert first["self_reported_digest"] == claim
    assert first["digest"] != second["digest"]


@pytest.mark.parametrize("case", ["root_link", "inner_link", "fifo", "too_large", "too_many"])
def test_what_cannot_be_verified_is_only_ever_self_reported(tmp_path: Path, case: str) -> None:
    checkpoint = tmp_path / "ckpt"
    checkpoint.mkdir()
    (checkpoint / "a").write_bytes(b"12345")
    target: Path = checkpoint
    limits: dict[str, int] = {}
    if case == "root_link":
        target = tmp_path / "link"
        target.symlink_to(checkpoint)
    elif case == "inner_link":
        (checkpoint / "b").symlink_to(checkpoint / "a")
    elif case == "fifo":
        os.mkfifo(checkpoint / "b")
    elif case == "too_large":
        limits = {"max_bytes": 4}
    else:
        (checkpoint / "b").write_bytes(b"")
        limits = {"max_entries": 1}

    bare = _run(tmp_path / "bare", path=target, **limits)
    claimed = _run(tmp_path / "claimed", path=target, digest=_sha(b"x"), **limits)
    assert bare is not None and claimed is not None
    assert "digest" not in bare and bare["not_verified_reason"]
    assert claimed["digest_source"] == "self_reported"
    assert claimed["digest"] == _sha(b"x")


def test_a_malformed_claim_and_no_ray_record_nothing_invented(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "ray.train", None)
    entry = _run(tmp_path, digest="md5:abc")
    assert entry == {"self_reported_digest_rejected": "not sha256:<64 hex>"}
    assert _manifest(tmp_path)["extensions"][EXTENSION_KEY]["worker"] == {}
    assert record_checkpoint("anything") is None


def test_the_training_error_propagates_and_is_recorded(tmp_path: Path) -> None:
    @capture_train_worker("train", data_dir=tmp_path)
    def loop() -> None:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        loop()
    assert _manifest(tmp_path)["status"] == "failure"


def test_a_capture_failure_never_fails_training(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(**_kwargs: Any) -> None:
        raise OSError("no store")

    monkeypatch.setattr(ray_train, "begin_capture", broken)

    @capture_train_worker(data_dir=tmp_path)
    def loop() -> int:
        assert record_checkpoint(tmp_path) is None
        return 5

    assert loop() == 5
    assert not list(tmp_path.glob("*/capsule.yaml"))


def test_strict_capture_refuses_an_overlap_as_a_ray_task_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[int] = []
    loop = capture_train_worker("inner", data_dir=tmp_path / "in")(lambda: ran.append(1))
    outer = capture_task("outer", data_dir=tmp_path / "out")(lambda: loop())

    outer()  # by default the loop runs beside the other capture
    assert ran == [1]
    monkeypatch.setenv("NOVAFABRIC_CAPTURE_STRICT", "1")
    with pytest.raises(ConcurrentCaptureRefused):
        outer()
    assert ran == [1]


def test_a_replay_divergence_is_not_a_capture_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def diverged(**_kwargs: Any) -> None:
        raise ReplayDivergenceError("no recorded run is left")

    monkeypatch.setattr(ray_train, "begin_capture", diverged)
    with pytest.raises(ReplayDivergenceError):
        capture_train_worker(data_dir=tmp_path)(lambda: None)()


def test_coroutines_are_refused() -> None:
    async def loop() -> None:
        return None

    with pytest.raises(TypeError):
        capture_train_worker()(loop)

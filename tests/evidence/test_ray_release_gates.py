"""Release gates for the experimental Ray evidence readers and receipts. Ray is not needed.

Cited by docs/integrations/ray-qa-matrix.md.
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from novafabric.adapters.ray_serve import capture_request, flush
from novafabric.adapters.ray_train import capture_train_worker
from novafabric.evidence.ray_serve_join import join_serve_evidence
from novafabric.evidence.ray_train_workers import aggregate_train_workers

# Built from two pieces so that no key literal is in the source.
_KEY = "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6"


def _only_capsule(store: Path) -> Path:
    (capsule,) = (path for path in store.iterdir() if path.is_dir())
    return capsule


def _link_one_file_out(capsule: Path, outside: Path) -> None:
    """Move a file of *capsule* away and leave a link to it: the bytes stay the same."""
    target = sorted(
        path for path in capsule.iterdir() if path.is_file() and path.name != "capsule.yaml"
    )[0]
    outside.mkdir()
    moved = target.rename(outside / target.name)
    target.symlink_to(moved)


def test_a_link_inside_a_serve_receipt_rejects_it(tmp_path: Path) -> None:
    store = tmp_path / "receipts"

    @capture_request("chat", data_dir=store, request_id=lambda: "r-1")
    def handle() -> int:
        return 1

    handle()
    assert flush(60)
    capsule = _only_capsule(store)
    _link_one_file_out(capsule, tmp_path / "outside")

    report = join_serve_evidence([], [capsule])

    assert [item.reason for item in report.rejected] == ["unreadable"]
    assert report.receipts_without_client_call == []


def test_a_link_inside_a_train_worker_capsule_rejects_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = ModuleType("ray.train")
    module.get_context = lambda: SimpleNamespace(  # type: ignore[attr-defined]
        get_world_rank=lambda: 0, get_world_size=lambda: 1,
        get_experiment_name=lambda: "exp",
    )
    monkeypatch.setitem(sys.modules, "ray", ModuleType("ray"))
    monkeypatch.setitem(sys.modules, "ray.train", module)
    store = tmp_path / "store"
    capture_train_worker("train", data_dir=store)(lambda: None)()
    capsule = _only_capsule(store)
    _link_one_file_out(capsule, tmp_path / "outside")

    report = aggregate_train_workers([capsule], expected_workers=1)

    assert [item.reason for item in report.rejected] == ["unreadable"]
    assert report.completeness != "complete"


def test_a_receipt_holds_nothing_of_the_request_but_its_id(tmp_path: Path) -> None:
    store = tmp_path / "receipts"
    request = SimpleNamespace(
        headers={
            "authorization": f"Bearer {_KEY}",
            "cookie": "session=cookie-canary-7d1",
            "x-request-id": "r-1",
        },
        url="http://serve.invalid/path-canary-3e9?token=query-canary-a4f",
    )

    @capture_request(
        "chat", data_dir=store, request_id=lambda req: req.headers.get("x-request-id")
    )
    def handle(req: SimpleNamespace) -> str:
        return "answer-canary-52b"

    handle(request)
    assert flush(60)

    stored = b"".join(path.read_bytes() for path in store.rglob("*") if path.is_file())
    assert b"r-1" in stored
    for text in (_KEY, "cookie-canary", "path-canary", "query-canary", "answer-canary"):
        assert text.encode() not in stored

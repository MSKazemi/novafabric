"""``record_registered_model`` follows holds and WORM locks and is recorded.

It adds to a stored ``capsule.yaml`` as ``nova consent record`` does, so it has the same
limits and leaves the same ``capsule.rewrite`` entry.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

from novafabric.audit import AuditLog, resolve_audit_log_path
from novafabric.interop.mlflow_link import MlflowLinkError
from novafabric.interop.mlflow_registry import record_registered_model
from novafabric.provenance import RegisteredModelRef

RUN = "01HZY0000000000000000000AA"
REF = RegisteredModelRef(
    registry="mlflow", name="credit", version="1", resolved_at="2026-01-01T00:00:00+00:00"
)


@pytest.fixture
def capsule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "nf"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    path = home / "capsules" / RUN
    path.mkdir(parents=True)
    manifest = {"run_id": RUN, "status": "success", "finished_at": "2026-01-02T00:00:00+00:00"}
    (path / "capsule.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    return path


def _registry(capsule: Path) -> Path:
    registry = capsule.parents[1] / "registries" / "other"
    registry.mkdir(parents=True, exist_ok=True)
    return registry


def _hold(capsule: Path) -> None:
    from novafabric.retention.holds import place_hold

    place_hold("other", "case 1", actor="t")


def _damaged_ledger(capsule: Path) -> None:
    (_registry(capsule) / "holds.jsonl").write_text("{broken\n")


def _worm_lock(capsule: Path) -> None:
    from novafabric.storage._local_worm import LocalWormAdapter

    LocalWormAdapter(_registry(capsule) / "worm.db").put(capsule.name, b"x", retention_days=30)


def _entries() -> list[tuple[str, str, dict[str, object]]]:
    log = resolve_audit_log_path()
    if not log.exists():
        return []
    return [
        (e.resource_id, e.actor, e.details)
        for e in AuditLog(log).query()
        if e.event_type.value == "capsule.rewrite"
    ]


@pytest.mark.parametrize(
    ("limit", "said"),
    [
        pytest.param(_hold, "legal hold", id="hold"),
        pytest.param(_damaged_ledger, "legal hold", id="damaged-ledger"),
        pytest.param(_worm_lock, "WORM lock", id="worm-lock"),
    ],
)
def test_a_held_capsule_keeps_its_manifest(
    capsule: Path, limit: Callable[[Path], None], said: str
) -> None:
    limit(capsule)
    before = (capsule / "capsule.yaml").read_bytes()
    with pytest.raises(MlflowLinkError, match=f"{said}.*Nothing was changed"):
        record_registered_model(capsule, REF)
    assert (capsule / "capsule.yaml").read_bytes() == before
    assert _entries() == []


def test_a_record_leaves_one_audit_entry_and_a_repeat_none(capsule: Path) -> None:
    replaced = hashlib.sha256((capsule / "capsule.yaml").read_bytes()).hexdigest()
    assert record_registered_model(capsule, REF) is True
    assert record_registered_model(capsule, REF) is False
    ((run, actor, details),) = _entries()
    assert (run, actor) == (RUN, "python-api")
    assert details == {
        "command": "record_registered_model",
        "capsule_dir": str(capsule.parent),
        "completed": True,
        "run_id": RUN,
        "replaced_manifest_sha256": replaced,
        "seal_overridden": False,
    }


def test_with_no_room_in_the_audit_log_nothing_is_changed(
    capsule: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "a-file").write_text("")
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "a-file" / "audit.jsonl"))
    before = (capsule / "capsule.yaml").read_bytes()
    with pytest.raises(MlflowLinkError, match="nothing was changed"):
        record_registered_model(capsule, REF)
    assert (capsule / "capsule.yaml").read_bytes() == before


def test_an_entry_that_fails_after_the_write_is_in_the_error(
    capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(self: object, **kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(AuditLog, "append", full)
    with pytest.raises(MlflowLinkError, match='was recorded.*"event_type": "capsule.rewrite"'):
        record_registered_model(capsule, REF)
    assert "registered_models" in (capsule / "capsule.yaml").read_text(encoding="utf-8")

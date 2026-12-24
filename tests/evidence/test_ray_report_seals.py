"""The Ray reports say how each capsule is sealed, and a broken or removed seal is no evidence."""
from __future__ import annotations

import json
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from _sealed_capsule import pin_signer_ca, seal_home
from seal._x509_pki import make_pki

from novafabric.adapters.ray_core import capture_task, new_invocation
from novafabric.adapters.ray_train import capture_train_worker
from novafabric.capsule._unseal import UnsealEvent, UnsealRecord
from novafabric.evidence.ray_attempts import RayAttemptReport, aggregate_ray_attempts
from novafabric.evidence.ray_train_workers import RayTrainRunReport, aggregate_train_workers

_Report = RayAttemptReport | RayTrainRunReport
#: Capture one finished capsule in a store; its directory, and the report over directories.
_Capture = Callable[[], tuple[Path, Callable[[list[Path]], _Report]]]


@pytest.fixture(params=["core", "train"])
def capture(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> _Capture:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_SEAL_CONFIG", raising=False)
    monkeypatch.delenv("NOVAFABRIC_SEAL_DB_PATH", raising=False)
    store = tmp_path / "store"

    def core() -> tuple[Path, Callable[[list[Path]], _Report]]:
        context = new_invocation()

        @capture_task("task", data_dir=store)
        def task() -> None: ...

        task(nova_context=context)
        (made,) = [p.parent for p in store.glob("*/capsule.yaml")]
        return made, lambda dirs: aggregate_ray_attempts(
            dirs, expected_logical_ids=[context.logical_id]
        )

    def train() -> tuple[Path, Callable[[list[Path]], _Report]]:
        module = ModuleType("ray.train")
        module.get_context = lambda: SimpleNamespace(  # type: ignore[attr-defined]
            get_world_rank=lambda: 0, get_world_size=lambda: 1, get_experiment_name=lambda: "exp"
        )
        monkeypatch.setitem(sys.modules, "ray", ModuleType("ray"))
        monkeypatch.setitem(sys.modules, "ray.train", module)
        capture_train_worker("train", data_dir=store)(lambda: None)()
        (made,) = [p.parent for p in store.glob("*/capsule.yaml")]
        return made, lambda dirs: aggregate_train_workers(dirs, expected_workers=1)

    return core if request.param == "core" else train


def _usable(report: _Report) -> list[Any]:
    if isinstance(report, RayTrainRunReport):
        return list(report.workers)
    return [attempt for operation in report.operations for attempt in operation.attempts]


def _refused(report: _Report) -> list[tuple[str, str | None]]:
    assert (report.completeness, _usable(report)) == ("partial", [])
    return [(r.reason, r.seal) for r in report.rejected]


def test_a_capsule_that_was_never_sealed_is_used_and_named(capture: _Capture) -> None:
    capsule, report = capture()
    found = report([capsule])
    assert found.completeness == "complete"
    assert [(one.seal, one.signer) for one in _usable(found)] == [("absent", None)]


def test_a_sealed_capsule_names_its_signer_and_an_edit_is_refused(
    capture: _Capture, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seal_home(tmp_path / "home", monkeypatch)
    capsule, report = capture()
    found = report([capsule])
    assert found.completeness == "complete"
    (one,) = _usable(found)
    assert one.seal == "valid" and one.signer.startswith("CN=")

    (capsule / "env.lock").write_text("changed: true\n")
    assert _refused(report([capsule])) == [("invalid_seal", "evidence_modified")]


def test_a_removed_seal_is_refused_where_the_seal_log_knows_the_run(
    capture: _Capture, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seal_home(tmp_path / "home", monkeypatch)
    capsule, report = capture()
    whole = Path(shutil.copytree(capsule, tmp_path / "whole" / capsule.name))
    shutil.rmtree(capsule / ".seal")
    assert _refused(report([capsule])) == [("invalid_seal", "seal_removed")]

    # On a host without the log nothing in the capsule says so: it reads as never sealed.
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "elsewhere"))
    alone = report([capsule])
    assert [(one.seal, one.signer) for one in _usable(alone)] == [("absent", None)]
    # Beside the sealed copy it does not pass there either.
    for pair in ([capsule, whole], [whole, capsule]):
        both = report(pair)
        assert (both.completeness, len(both.conflicts), _usable(both)) == ("partial", 1, [])


@pytest.mark.parametrize("record", [None, "good", "unusable"])
def test_a_seal_that_was_moved_away_is_refused_on_any_host(
    capture: _Capture, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, record: str | None
) -> None:
    """A record of the removal does not bring the seal back, and anyone can write one."""
    seal_home(tmp_path / "home", monkeypatch)
    capsule, report = capture()
    kept = ".seal.unsealed-20260101T000000Z"
    (capsule / ".seal").rename(capsule / kept)
    if record == "unusable":
        shutil.rmtree(capsule / kept)
        (capsule / "unseal-record.json").write_text("not json")
    elif record == "good":
        event = UnsealEvent(
            unsealed_at="2026-01-01T00:00:00Z", unsealed_by="me", reason="r", command="c",
            seal_moved_to=kept, seal_verified_before_removal=True,
        )
        (capsule / "unseal-record.json").write_text(
            UnsealRecord(events=[event]).model_dump_json()
        )
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "elsewhere"))
    expected = "seal_removed" if record is None else "unsealed"
    assert _refused(report([capsule])) == [("invalid_seal", expected)]


def test_a_seal_by_another_signer_is_refused_only_under_a_pinned_ca(
    capture: _Capture, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ours, other = make_pki("ours"), make_pki("other")
    pin_signer_ca(tmp_path, monkeypatch, signer=other.leaf, trusted=ours)
    capsule, report = capture()
    assert _refused(report([capsule])) == [("invalid_seal", "signer_chain_invalid")]

    # Without the pin the seal is accepted, and the report names who signed it.
    monkeypatch.delenv("NOVAFABRIC_SEAL_CONFIG")
    found = report([capsule])
    assert found.completeness == "complete"
    (one,) = _usable(found)
    assert one.seal == "valid" and "other-signer" in one.signer


def test_a_report_of_an_earlier_version_still_loads(capture: _Capture) -> None:
    capsule, report = capture()
    found = report([capsule])
    data = json.loads(found.model_dump_json())
    attempts = [one for operation in data.get("operations", []) for one in operation["attempts"]]
    for one in data.get("workers", []) + attempts:
        del one["seal"], one["signer"]
    assert [one.seal for one in _usable(type(found).model_validate(data))] == [None]

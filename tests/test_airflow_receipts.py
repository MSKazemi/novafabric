"""Detached correlation receipts of integrations/airflow. Airflow is not imported."""

from __future__ import annotations

import json
import shutil
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

SRC = Path(__file__).resolve().parent.parent / "integrations" / "airflow" / "src"
sys.path.insert(0, str(SRC))

from novafabric_airflow import evidence, receipts  # noqa: E402

from novafabric.evidence.merkle import capsule_root as nova_capsule_root  # noqa: E402

ATTEMPT = evidence.Attempt("d", "r", "run", -1, 1)
TASK: dict[str, Any] = {"dag_id": "d", "dag_run_id": "r", "task_id": "run", "map_index": -1}
RUN_ID = "01MAHV03GR9WB4G9YZR1YXFRFF"


def _capsule(root: Path, name: str = RUN_ID, body: str = "a") -> Path:
    capsule = root / "attempt" / name
    (capsule / "outputs").mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(f"run_id: {name}\n", encoding="utf-8")
    (capsule / "outputs" / "out.txt").write_text(body, encoding="utf-8")
    return capsule


def _roots(tmp_path: Path) -> tuple[Path, Path]:
    capsules, store = tmp_path / "capsules", tmp_path / "receipts"
    capsules.mkdir()
    store.mkdir()
    return capsules, store


def _record(
    store: Path, capsules: Path, capsule: Path, attempt: evidence.Attempt = ATTEMPT
) -> receipts.Receipt:
    receipt = receipts.record(attempt, str(capsule), str(capsules), str(store))
    assert receipt is not None
    return receipt


def test_digest_is_the_same_as_novafabric_computes(tmp_path: Path) -> None:
    capsules, _ = _roots(tmp_path)
    capsule = _capsule(capsules)
    (capsule / "outputs-b").write_text("b", encoding="utf-8")  # component ordering
    (capsule / "scores.jsonl").write_text("{}\n", encoding="utf-8")
    expected = nova_capsule_root(
        capsule, exclude=lambda p: p.name in {"scores.jsonl", "comments.jsonl"}
    )
    assert receipts.capsule_digest(capsule) == expected


def test_receipt_is_persisted_outside_the_capsule_and_states_trust(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    capsule = _capsule(capsules)
    before = sorted(capsule.rglob("*"))
    receipt = _record(store, capsules, capsule)

    assert sorted(capsule.rglob("*")) == before
    (path,) = store.rglob("*.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["capsule_digest"] == receipts.capsule_digest(capsule)
    assert data["capsule_run_id"] == RUN_ID
    assert data["capsule_path"] == f"attempt/{RUN_ID}"
    assert data["identity_trust"] == data["digest_trust"] == "self-reported"
    assert str(tmp_path) not in path.read_text(encoding="utf-8")
    assert receipts.load(str(store), **TASK) == receipts.Loaded((receipt,), 0, ())
    assert receipts.check_receipt(receipt, str(capsules)) == receipts.VERIFIED


def test_wrong_hash_is_a_mismatch_and_a_lost_capsule_unavailable(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    capsule = _capsule(capsules)
    receipt = _record(store, capsules, capsule)
    (capsule / "outputs" / "out.txt").write_text("edited", encoding="utf-8")
    assert receipts.check_receipt(receipt, str(capsules)) == receipts.MISMATCH
    shutil.rmtree(capsule)
    assert receipts.check_receipt(receipt, str(capsules)) == receipts.UNAVAILABLE


def test_a_link_in_the_capsule_is_never_followed(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    capsule = _capsule(capsules)
    (tmp_path / "secret").write_text("s", encoding="utf-8")
    (capsule / "outputs" / "link").symlink_to(tmp_path / "secret")
    assert receipts.record(ATTEMPT, str(capsule), str(capsules), str(store)) is None
    assert list(store.iterdir()) == []


def test_duplicate_delivery_keeps_the_first_receipt(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    capsule = _capsule(capsules)
    first = _record(store, capsules, capsule)
    again = _record(store, capsules, capsule)
    assert again == first  # including recorded_at: nothing was rewritten
    assert len([p for p in store.rglob("*") if p.is_file()]) == 1


def test_out_of_order_tries_are_listed_by_try_number(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    late = _record(
        store, capsules, _capsule(capsules, "B", "2"), replace(ATTEMPT, try_number=2)
    )
    early = _record(store, capsules, _capsule(capsules, "A", "1"))
    assert receipts.load(str(store), **TASK) == receipts.Loaded((early, late), 0, ())


def test_two_capsules_for_one_try_are_reported_as_a_conflict(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    _record(store, capsules, _capsule(capsules, "A", "1"))
    _record(store, capsules, _capsule(capsules, "B", "2"))
    loaded = receipts.load(str(store), **TASK)
    assert len(loaded.receipts) == 2 and loaded.conflicting_tries == (1,)


def test_forged_or_misfiled_receipts_are_rejected(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    good = _record(store, capsules, _capsule(capsules))
    (path,) = store.rglob("*.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    forgeries = [
        {**data, "digest_trust": "verified"},
        {**data, "dag_run_id": "another-run"},
        {**data, "capsule_digest": "sha256:" + "0" * 64},  # id no longer matches
        {**data, "extra": "x"},
        {**data, "try_number": "1"},
    ]
    for index, forged in enumerate(forgeries):
        (path.parent / f"forged{index}.json").write_text(json.dumps(forged), encoding="utf-8")
    (path.parent / "junk.json").write_text("{", encoding="utf-8")
    (path.parent / "big.json").write_text(" " * 100_000, encoding="utf-8")
    loaded = receipts.load(str(store), **TASK)
    assert loaded.receipts == (good,) and loaded.rejected == len(forgeries) + 2


def test_a_locator_outside_the_capsule_root_is_not_read(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    receipt = _record(store, capsules, _capsule(capsules))
    _capsule(tmp_path / "elsewhere")
    forged = replace(receipt, capsule_path=f"../elsewhere/attempt/{RUN_ID}")
    assert receipts.check_receipt(forged, str(capsules)) == receipts.UNAVAILABLE


@pytest.mark.parametrize(
    "attempt",
    [replace(ATTEMPT, dag_run_id="x" * 251), replace(ATTEMPT, task_id=""),
     replace(ATTEMPT, try_number=-1)],
)
def test_bad_metadata_writes_nothing(tmp_path: Path, attempt: evidence.Attempt) -> None:
    capsules, store = _roots(tmp_path)
    capsule = _capsule(capsules)
    assert receipts.record(attempt, str(capsule), str(capsules), str(store)) is None
    assert list(store.iterdir()) == []


def test_a_receipt_failure_returns_none_and_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsules, store = _roots(tmp_path)
    capsule = _capsule(capsules)
    warnings: list[str] = []
    monkeypatch.setattr(
        receipts.log, "warning", lambda msg, *args: warnings.append(msg % args)
    )

    def boom(*_: object) -> None:
        raise RuntimeError("secret-looking detail")

    monkeypatch.setattr(receipts.os, "link", boom)
    assert receipts.record(ATTEMPT, str(capsule), str(capsules), str(store)) is None
    assert warnings == ["correlation receipt not written: RuntimeError"]
    assert [p for p in store.rglob("*") if p.is_file()] == []  # no partial file left


def test_store_inside_the_capsule_or_missing_is_refused(tmp_path: Path) -> None:
    capsules, _ = _roots(tmp_path)
    capsule = _capsule(capsules)
    gone = tmp_path / "gone"
    for store in (str(capsule), str(capsule / "outputs"), str(gone), ""):
        assert receipts.record(ATTEMPT, str(capsule), str(capsules), store) is None
    assert not gone.exists() and list(capsule.rglob("*.json")) == []


#: Written by version 0.1.0 of the format, before ``deployment`` existed.
_OLD_DIRECTORY = "ee43ed30c13e305c388a35239a33c4f3"
_OLD_RECEIPT = {
    "capsule_digest": "sha256:46b4fcb9c855a8d34a1f3e5eb29a07969bfe644923a8e8e7bbfe754722ae27b9",
    "capsule_path": f"attempt/{RUN_ID}", "capsule_run_id": RUN_ID,
    "dag_id": "d", "dag_run_id": "r", "digest_trust": "self-reported",
    "identity_trust": "self-reported", "map_index": -1,
    "receipt_id": "38b2bb5f5d1699a29c54b4b52de761a048c7dee9dfe49a012de4c72bd45524d2",
    "recorded_at": "2026-12-24T04:57:59.209359+00:00", "schema_version": "0.1.0",
    "task_id": "run", "try_number": 1,
}


def _store_old(store: Path, **changes: object) -> None:
    directory = store / _OLD_DIRECTORY
    directory.mkdir(exist_ok=True)
    (directory / f"{_OLD_RECEIPT['receipt_id']}.json").write_text(
        json.dumps({**_OLD_RECEIPT, **changes}), encoding="utf-8")


def test_an_old_receipt_is_read_and_keeps_its_place(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    capsule = _capsule(capsules)
    _store_old(store)
    (old,) = receipts.load(str(store), **TASK).receipts
    assert (old.schema_version, old.deployment) == ("0.1.0", None)
    assert receipts.check_receipt(old, str(capsules)) == receipts.VERIFIED
    # The same capsule recorded again goes to the same file, which stays as it was.
    assert ATTEMPT.directory_name() == _OLD_DIRECTORY
    assert _record(store, capsules, capsule) == old


@pytest.mark.parametrize("changes", [
    {"deployment": "a"}, {"deployment": None},
    {"schema_version": "0.2.0", "deployment": None},
    {"schema_version": "0.2.0", "deployment": "a"}, {"schema_version": "0.3.0"},
])
def test_a_receipt_with_an_impossible_deployment_is_rejected(
    tmp_path: Path, changes: dict[str, object]
) -> None:
    _, store = _roots(tmp_path)
    _store_old(store, **changes)
    for deployment in (None, "a"):
        loaded = receipts.load(str(store), **TASK, deployment=deployment)
        assert (loaded.receipts, loaded.unknown_deployment, loaded.rejected) == ((), (), 1)


def test_deployments_with_the_same_ids_do_not_mix(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    mine = _record(store, capsules, _capsule(capsules, "A"), replace(ATTEMPT, deployment="a"))
    other = _record(store, capsules, _capsule(capsules, "B"), replace(ATTEMPT, deployment="b"))
    assert mine.schema_version == "0.2.0" and mine.attempt.deployment == "a"
    assert len({p.parent for p in store.rglob("*.json")}) == 2
    for name, receipt in (("a", mine), ("b", other)):
        assert receipts.load(str(store), **TASK, deployment=name) == receipts.Loaded(
            (receipt,), 0, ())
        assert receipts.load_run(
            str(store), dag_id="d", dag_run_id="r", deployment=name) == ((receipt,), 0)


def test_a_missing_deployment_is_unknown_and_never_equal(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    unnamed = _record(store, capsules, _capsule(capsules, "A"))
    named = _record(store, capsules, _capsule(capsules, "B"), replace(ATTEMPT, deployment="a"))
    assert "deployment" not in json.loads(
        next(store.rglob(f"{unnamed.receipt_id}.json")).read_text(encoding="utf-8"))
    for asked, found, unknown in (("a", named, unnamed), (None, unnamed, named)):
        loaded = receipts.load(str(store), **TASK, deployment=asked)
        assert (loaded.receipts, loaded.unknown_deployment) == ((found,), (unknown,))
    loaded = receipts.load(str(store), **TASK, deployment="b")
    assert (loaded.receipts, loaded.unknown_deployment) == ((), (unnamed,))
    with pytest.raises(ValueError):
        receipts.load(str(store), **TASK, deployment="")


@pytest.mark.parametrize("deployment", ["", "x" * 251, 1])
def test_a_bad_deployment_name_writes_nothing(tmp_path: Path, deployment: object) -> None:
    capsules, store = _roots(tmp_path)
    attempt = replace(ATTEMPT, deployment=deployment)
    assert receipts.record(
        attempt, str(_capsule(capsules)), str(capsules), str(store)) is None
    assert list(store.iterdir()) == []

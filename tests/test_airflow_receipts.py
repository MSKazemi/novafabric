"""Detached correlation receipts of integrations/airflow. Airflow is not imported."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import asdict, replace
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


def _put(store: Path, receipt: receipts.Receipt) -> None:
    """File *receipt* as somebody who knows the format would: matching id and place."""
    forged = replace(receipt, receipt_id=receipts._receipt_id(
        receipt.attempt, receipt.capsule_run_id, receipt.capsule_digest))
    directory = store / forged.attempt.directory_name()
    directory.mkdir(exist_ok=True)
    (directory / f"{forged.receipt_id}.json").write_text(
        json.dumps(receipts._fields(forged)), encoding="utf-8")


def _load(store: Path, attempt: evidence.Attempt) -> receipts.Loaded:
    return receipts.load(
        str(store), dag_id=attempt.dag_id, dag_run_id=attempt.dag_run_id,
        task_id=attempt.task_id, map_index=attempt.map_index, deployment=attempt.deployment)


def test_mapped_tasks_keep_their_own_receipts_over_retries(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    recorded: dict[int, list[receipts.Receipt]] = {}
    for try_number in (2, 1):  # the later try is delivered first
        for index in (10, 1, 0, -1):  # -1 is a task that is not mapped
            attempt = replace(ATTEMPT, map_index=index, try_number=try_number)
            capsule = _capsule(capsules, f"M{index}T{try_number}")
            receipt = _record(store, capsules, capsule, attempt)
            assert _record(store, capsules, capsule, attempt) == receipt
            recorded.setdefault(index, []).insert(0, receipt)
    assert len(list(store.iterdir())) == len(list(store.rglob("*.json"))) == 8
    for index, mine in recorded.items():
        assert _load(store, replace(ATTEMPT, map_index=index)) == receipts.Loaded(
            tuple(mine), 0, ())
    assert _load(store, replace(ATTEMPT, map_index=2)).receipts == ()


def test_a_receipt_does_not_count_for_another_map_index(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    first, second = replace(ATTEMPT, map_index=0), replace(ATTEMPT, map_index=1)
    capsule = _capsule(capsules)
    receipt = _record(store, capsules, capsule, first)
    (path,) = store.rglob("*.json")
    other = store / second.directory_name()
    other.mkdir()
    shutil.copy(path, other / path.name)  # misfiled
    edited = {**json.loads(path.read_text(encoding="utf-8")), "map_index": 1}
    (other / "edited.json").write_text(json.dumps(edited), encoding="utf-8")
    assert _load(store, second) == receipts.Loaded((), 2, ())
    assert _load(store, first).receipts == (receipt,)

    # A claim made with the right id is read, and both sides show the capsule as shared.
    _record(store, capsules, capsule, second)
    for attempt in (first, second):
        loaded = _load(store, attempt)
        assert len(loaded.receipts) == 1 and loaded.shared_capsules == (RUN_ID,)


@pytest.mark.parametrize("letter", ["x", "é", "\U0001f600"])
@pytest.mark.parametrize("field", ["dag_id", "dag_run_id", "task_id", "deployment"])
def test_the_longest_identifier_is_kept_and_a_longer_one_is_not_read(
    tmp_path: Path, field: str, letter: str
) -> None:
    capsules, store = _roots(tmp_path)
    longest = replace(ATTEMPT, **{field: letter * receipts.MAX_ID_CHARS})
    receipt = _record(store, capsules, _capsule(capsules), longest)
    assert _load(store, longest) == receipts.Loaded((receipt,), 0, ())

    too_long = replace(longest, **{field: letter * (receipts.MAX_ID_CHARS + 1)})
    assert receipts.record(
        too_long, str(capsules / "attempt" / RUN_ID), str(capsules), str(store)) is None
    assert not (store / too_long.directory_name()).exists()
    _put(store, replace(receipt, **{field: getattr(too_long, field)}))
    loaded = _load(store, too_long)
    assert (loaded.receipts, loaded.rejected) == ((), 1)


@pytest.mark.parametrize("changes", [
    {"recorded_at": "x" * 41}, {"recorded_at": "x"}, {"recorded_at": ""},
    {"recorded_at": "2026-12-24T04:57:59.209359+00:00" + " " * 60_000},
    {"capsule_path": "x" * 4097}, {"capsule_path": "x" * 60_000},
])
def test_a_field_the_id_does_not_cover_is_bounded_too(
    tmp_path: Path, changes: dict[str, str]
) -> None:
    capsules, store = _roots(tmp_path)
    receipt = _record(store, capsules, _capsule(capsules))
    _put(store, replace(receipt, **changes))  # the same id, so the same file
    assert _load(store, ATTEMPT) == receipts.Loaded((), 1, ())


def test_a_receipt_of_another_tenant_cannot_be_relabelled(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    theirs, mine = replace(ATTEMPT, deployment="a"), replace(ATTEMPT, deployment="b")
    receipt = _record(store, capsules, _capsule(capsules), theirs)
    (path,) = store.rglob("*.json")
    relabelled = {**json.loads(path.read_text(encoding="utf-8")), "deployment": "b"}
    directory = store / mine.directory_name()
    directory.mkdir()
    (directory / path.name).write_text(json.dumps(relabelled), encoding="utf-8")
    assert _load(store, mine) == receipts.Loaded((), 1, ())

    # Unsigned, so a tenant can claim the capsule with a correct id. That is not hidden:
    # the digest is right, and the capsule is reported as claimed by both.
    _put(store, replace(receipt, deployment="b"))
    (directory / path.name).unlink()
    for attempt in (theirs, mine):
        loaded = _load(store, attempt)
        assert [r.deployment for r in loaded.receipts] == [attempt.deployment]
        assert (loaded.rejected, loaded.shared_capsules) == (0, (RUN_ID,))


def test_a_reference_into_another_tenants_capsules_is_not_read(tmp_path: Path) -> None:
    ours, store = _roots(tmp_path)
    theirs = tmp_path / "theirs"
    capsule = _capsule(theirs)
    receipt = _record(store, theirs, capsule, replace(ATTEMPT, deployment="a"))
    assert receipts.check_receipt(receipt, str(theirs)) == receipts.VERIFIED
    (ours / "attempt").symlink_to(theirs / "attempt")
    for path in (receipt.capsule_path, str(capsule), f"../theirs/{receipt.capsule_path}"):
        reference = replace(receipt, capsule_path=path, deployment="b")
        assert receipts.check_receipt(reference, str(ours)) == receipts.UNAVAILABLE
    # Nor can one be recorded: the capsule is not below the tenant's own root.
    linked = ours / "attempt" / RUN_ID
    assert receipts.record(ATTEMPT, str(linked), str(ours), str(store)) is None


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        ("'2027-01-04T00:00:01.000000Z'", "'2027-01-04T00:00:02.000000Z'", True),
        ("2027-01-04T01:00:01+01:00", '"2027-01-04T00:00:02Z"', True),
        ("'2027-01-04T00:00:02.000000Z'", "'2027-01-04T00:00:01.000000Z'", False),
        ("'2027-01-04T00:00:01.000000Z'", "'2027-01-04T00:00:01.000000Z'", False),
        ("'2027-01-04T00:00:01.000000Z'", "'2027-01-04T00:00:02'", False),  # no time zone
        ("'2027-01-04T00:00:01.000000Z'", "yesterday", False),
        ("'2027-01-04T00:00:01.000000Z'", None, False),
        ("'2027-01-04T00:00:01Z'", "'2027-01-04T00:00:02Z'\ncreated_at: '2027-01-04T00:00:03Z'",
         False),
    ],
)
def test_tries_are_in_order_only_if_each_capsule_started_later(
    tmp_path: Path, first: str, second: str | None, expected: bool
) -> None:
    capsules, store = _roots(tmp_path)
    found = []
    for number, name, start in ((1, "A", first), (2, "B", second)):
        capsule = _capsule(capsules, name)
        if start is not None:
            with (capsule / "capsule.yaml").open("a", encoding="utf-8") as manifest:
                manifest.write(f"created_at: {start}\n")
        found.append(_record(store, capsules, capsule, replace(ATTEMPT, try_number=number)))
    # The order they are given in does not matter.
    assert receipts.tries_in_order(found, str(capsules)) is expected
    assert receipts.tries_in_order(found[::-1], str(capsules)) is expected
    # One try has nothing to be compared with.
    assert receipts.tries_in_order(found[1:], str(capsules)) is True
    shutil.rmtree(capsules / "attempt" / "B")
    assert receipts.tries_in_order(found, str(capsules)) is False


@pytest.mark.parametrize("kind", ["fifo", "link", "directory", "huge"])
def test_a_start_is_read_from_a_plain_file_only(tmp_path: Path, kind: str) -> None:
    """Reading a FIFO would wait for a writer that never comes."""
    capsules, store = _roots(tmp_path)
    found = []
    for number, name in ((1, "A"), (2, "B")):
        capsule = _capsule(capsules, name)
        manifest = capsule / "capsule.yaml"
        manifest.write_text(f"created_at: '2027-01-04T00:00:0{number}Z'\n", encoding="utf-8")
        found.append(_record(store, capsules, capsule, replace(ATTEMPT, try_number=number)))
    assert receipts.tries_in_order(found, str(capsules)) is True
    text = manifest.read_bytes()
    manifest.unlink()
    if kind == "fifo":
        os.mkfifo(manifest)
    elif kind == "link":
        (tmp_path / "other.yaml").write_bytes(text)
        manifest.symlink_to(tmp_path / "other.yaml")
    elif kind == "directory":
        manifest.mkdir()
    else:
        with manifest.open("wb") as handle:
            handle.write(text)
            handle.truncate(receipts._MAX_MANIFEST_BYTES + 1)
    code = (
        "import json, sys\n"
        "from novafabric_airflow import receipts\n"
        "found = [receipts.Receipt(**f) for f in json.loads(sys.argv[1])]\n"
        "print(receipts.tries_in_order(found, sys.argv[2]))\n"
    )
    fields = json.dumps([asdict(r) for r in found])
    # A child process, so that a read that waits fails this test and not the whole run.
    done = subprocess.run(
        [sys.executable, "-c", code, fields, str(capsules)], env={"PYTHONPATH": str(SRC)},
        capture_output=True, text=True, check=False, timeout=30)
    assert (done.stdout, done.stderr) == ("False\n", "")


@pytest.mark.parametrize("how", ["absolute", "dots", "link", "link loop", "nul"])
def test_no_start_is_read_outside_the_capsule_root(tmp_path: Path, how: str) -> None:
    """For a caller that did not ask ``check_receipt`` first."""
    capsules, store = _roots(tmp_path)
    found = []
    for number, root in ((1, capsules), (2, tmp_path / "theirs")):
        capsule = _capsule(root, f"RUN{number}")
        (capsule / "capsule.yaml").write_text(
            f"created_at: '2027-01-04T00:00:0{number}Z'\n", encoding="utf-8")
        found.append(_record(store, root, capsule, replace(ATTEMPT, try_number=number)))
    path = {
        "absolute": str(capsule),
        "dots": "../theirs/attempt/RUN2",
        "link": "linked/RUN2",
        "link loop": "loop/RUN2",
        "nul": "attempt/\0/RUN2",
    }[how]
    (capsules / "linked").symlink_to(tmp_path / "theirs" / "attempt")
    (capsules / "loop").symlink_to(capsules / "loop")
    found[1] = replace(found[1], capsule_path=path)
    assert receipts.tries_in_order(found, str(capsules)) is False
    # The same capsule below the root is read.
    shutil.copytree(capsule, capsules / "attempt" / "RUN2")
    found[1] = replace(found[1], capsule_path="attempt/RUN2")
    assert receipts.tries_in_order(found, str(capsules)) is True


LOOP = evidence.Loop("0198c0de-0000-7000-8000-000000000001", 1, 2)


def test_a_loop_receipt_names_its_iteration(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    plain = _record(store, capsules, _capsule(capsules, "A"))
    looped = _record(store, capsules, _capsule(capsules, "B"), replace(ATTEMPT, loop=LOOP))
    # Outside a loop nothing changes, so an older copy still reads those receipts.
    assert (plain.schema_version, looped.schema_version) == ("0.2.0", "0.3.0")
    stored = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in store.rglob("*.json")}
    assert "loop" not in stored[plain.receipt_id]
    assert stored[looped.receipt_id]["loop"] == {
        "region_id": LOOP.region_id, "trajectory": 1, "iteration": 2}
    assert {r.attempt.loop for r in receipts.load(str(store), **TASK).receipts} == {None, LOOP}


def test_iterations_of_a_loop_are_not_conflicting_tries(tmp_path: Path) -> None:
    capsules, store = _roots(tmp_path)
    first, second = replace(LOOP, iteration=1), replace(LOOP, iteration=2)
    later = _record(store, capsules, _capsule(capsules, "B"), replace(ATTEMPT, loop=second))
    early = _record(store, capsules, _capsule(capsules, "A"), replace(ATTEMPT, loop=first))
    loaded = receipts.load(str(store), **TASK)
    assert (loaded.receipts, loaded.conflicting_tries) == ((early, later), ())

    _record(store, capsules, _capsule(capsules, "C"), replace(ATTEMPT, loop=second))
    loaded = receipts.load(str(store), **TASK)
    assert loaded.conflicting_tries == (1,)
    assert receipts.conflicts(loaded.receipts) == {(second, 1)}


def test_a_receipt_without_a_position_conflicts_with_every_iteration_of_its_try(
    tmp_path: Path,
) -> None:
    capsules, store = _roots(tmp_path)
    looped = replace(ATTEMPT, loop=LOOP)
    _record(store, capsules, _capsule(capsules, "A"), looped)
    _record(store, capsules, _capsule(capsules, "B"), replace(looped, try_number=2))
    _record(store, capsules, _capsule(capsules, "C"))  # its position could not be read
    loaded = receipts.load(str(store), **TASK)
    assert receipts.conflicts(loaded.receipts) == {(None, 1), (LOOP, 1)}


@pytest.mark.parametrize("changes", [
    {"iteration": 0}, {"iteration": -1}, {"iteration": 2**31}, {"iteration": "2"},
    {"iteration": True}, {"trajectory": 0}, {"region_id": "../x"}, {"region_id": ""},
    {"region_id": None}, {"region_id": LOOP.region_id.upper()},
])
def test_a_hostile_loop_position_is_refused(tmp_path: Path, changes: dict[str, Any]) -> None:
    capsules, store = _roots(tmp_path)
    capsule = _capsule(capsules)
    attempt = replace(ATTEMPT, loop=replace(LOOP, **changes))
    assert receipts.record(attempt, str(capsule), str(capsules), str(store)) is None

    good = _record(store, capsules, capsule, replace(ATTEMPT, loop=LOOP))
    (path,) = store.rglob("*.json")
    fields = json.loads(path.read_text(encoding="utf-8"))
    for loop in ({**fields["loop"], **changes}, {}, None, [1], {**fields["loop"], "x": 1}):
        path.write_text(json.dumps({**fields, "loop": loop}), encoding="utf-8")
        assert receipts.load(str(store), **TASK).rejected == 1, loop
    path.write_text(json.dumps(fields), encoding="utf-8")
    assert receipts.load(str(store), **TASK).receipts == (good,)

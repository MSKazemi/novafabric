"""Text that left a capsule, or a whole run, leaves search and most of the files.

``nova redact`` rewrote the capsule and left the content index as it was, so a
search went on showing the removed secret, and ``--reindex`` skipped the run as
already indexed. Deleting rows alone leaves the words in the FTS5 segments and in
free space, so they are merged and zeroed. That reduces what is left and may not
remove all of it: only ``--reindex --all`` is held to the bytes of the files.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import threading
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from typer.testing import CliRunner

from novafabric._sqlite_util import connect_sqlite
from novafabric.capsule._relist import RelistError, stale_entries
from novafabric.capture.finalize import evidence_digests
from novafabric.cli.main import app
from novafabric.eval.score_store import ScoreTurnBusyError, score_turn
from novafabric.eval.scores import Score, ScoreSource, ScoreValueType, append_score
from novafabric.lineage._importer import index_capsule_lineage
from novafabric.lineage._store import LineageStore
from novafabric.query import content_index as ci
from novafabric.registry.redaction_purge import forget_redacted_text
from novafabric.registry.runs_cache import ensure_runs_cache, prune_gone_runs_under
from novafabric.registry.store import get_connection

pytestmark = pytest.mark.skipif(not ci.fts5_available(), reason="sqlite build lacks FTS5")

# Built from two pieces, so no scanner reads this file as holding a token.
SECRET = "ghp_" + "Zq9" * 12
#: What the index would hold: the tokenizer splits at "_" and folds case.
TRACE = SECRET[4:].lower().encode()


def _capsule(store: Path, run_id: str, text: str) -> Path:
    cap = store / run_id
    cap.mkdir(parents=True)
    (cap / "capsule.yaml").write_text(yaml.safe_dump({
        "run_id": run_id,
        "status": "success",
        "created_at": "2026-12-01T10:00:00Z",
        "command": ["agent", "--note", text],
    }))
    (cap / "model-calls.jsonl").write_text(json.dumps({
        "gen_ai.request.messages": [{"role": "user", "content": f"invoice key {text}"}],
    }) + "\n")
    return cap


def _files_holding_the_secret(home: Path) -> list[str]:
    return [
        path.name
        for path in sorted(home.glob("*.db*"))
        if TRACE in path.read_bytes().lower()
    ]


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "nf"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(home / "capsules"))
    return home


def _indexed(home: Path) -> Path:
    cap = _capsule(home / "capsules", "run-secret", SECRET)
    for n in range(5):
        _capsule(home / "capsules", f"run-{n}", "nothing")
    result = CliRunner().invoke(app, ["search", "--reindex"])
    assert result.exit_code == 0, result.output
    assert _files_holding_the_secret(home)
    return cap


def test_redact_takes_the_secret_out_of_search(home: Path) -> None:
    cap = _indexed(home)

    result = CliRunner().invoke(app, ["redact", str(cap)])

    assert result.exit_code == 0, result.output
    found = CliRunner().invoke(app, ["search", SECRET, "--json"])
    assert json.loads(found.stdout)["items"] == []
    # The run is still searchable by what the redaction left.
    kept = CliRunner().invoke(app, ["search", "invoice", "--json"])
    assert "run-secret" in {item["run_id"] for item in json.loads(kept.stdout)["items"]}


def test_the_server_redact_takes_it_out_too(home: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    _indexed(home)
    token = "test-token-" + "0123456789abcdef"
    api = create_app(
        token=token, capsule_dir=home / "capsules", db_path=home / "registry.db", static_dir=None
    )
    headers = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {token}"}

    with TestClient(api) as client:
        response = client.post(
            "/api/runs/run-secret/redact", headers=headers, json={"confirmed": True}
        )

    assert response.status_code == 200, response.text
    assert response.json()["derived_copies_cleared"] is True
    with sqlite3.connect(home / "registry.db") as conn:
        assert ci.search_content(conn, SECRET, create=False) == []
        assert TRACE not in "\n".join(conn.iterdump()).lower().encode()


def test_redact_says_when_a_database_could_not_be_cleared(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _indexed(home)

    def busy(conn: sqlite3.Connection, **_: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr("novafabric.registry.redaction_purge.scrub_database", busy)

    result = CliRunner().invoke(app, ["redact", str(cap)])

    assert result.exit_code == 1, result.output
    assert "registry.db" in result.stderr
    assert SECRET not in (cap / "model-calls.jsonl").read_text()


def test_nothing_is_created_where_nothing_was_indexed(home: Path) -> None:
    cap = _capsule(home / "capsules", "run-secret", "nothing")

    assert forget_redacted_text(cap, "run-secret") == []
    assert list(home.glob("*.db")) == []


@pytest.mark.parametrize("force", [False, True], ids=["plain", "all"])
def test_reindex_reads_a_rewritten_capsule_and_drops_the_old_text(
    home: Path, force: bool
) -> None:
    cap = _indexed(home)
    for name in ("capsule.yaml", "model-calls.jsonl"):
        (cap / name).write_text((cap / name).read_text().replace(SECRET, "gone"))
    with sqlite3.connect(home / "registry.db") as conn:
        conn.execute("DELETE FROM runs_cache")

    args = ["search", "--reindex", *(["--all"] if force else [])]
    result = CliRunner().invoke(app, args)

    assert result.exit_code == 0, result.output
    with closing(sqlite3.connect(home / "registry.db")) as conn:
        assert ci.search_content(conn, SECRET, create=False) == []
    if force:  # the rebuild: the one step that promises the text is gone
        assert _files_holding_the_secret(home) == []


def test_a_table_of_an_earlier_release_gets_the_stamp_and_is_read_again(home: Path) -> None:
    cap = _indexed(home)
    with sqlite3.connect(home / "registry.db") as conn:
        conn.execute("ALTER TABLE capsule_index_state DROP COLUMN source_stamp")
    for name in ("capsule.yaml", "model-calls.jsonl"):
        (cap / name).write_text((cap / name).read_text().replace(SECRET, "gone"))

    with sqlite3.connect(home / "registry.db") as conn:
        ci.maybe_index_capsule(conn, cap, "run-secret")
        assert ci.search_content(conn, SECRET, create=False) == []
        # The earlier release's insert names no new column and still works.
        conn.execute(
            "INSERT OR REPLACE INTO capsule_index_state"
            " (run_id, indexed_at, doc_count, skipped, corpus_rev) VALUES ('x','t',0,0,'v0')"
        )


def test_a_rewritten_capsule_that_cannot_be_read_is_not_found_by_old_text(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _indexed(home)
    (cap / "model-calls.jsonl").write_text("{}\n")

    def boom(*a: object, **k: object) -> None:
        raise OSError("unreadable")

    monkeypatch.setattr(ci, "index_capsule", boom)
    with sqlite3.connect(home / "registry.db") as conn:
        ci.maybe_index_capsule(conn, cap, "run-secret")
        assert ci.search_content(conn, SECRET, create=False) == []


def test_text_read_before_a_rewrite_is_not_written_after_it(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, "r1", SECRET)
    conn = sqlite3.connect(":memory:")
    stamp = ci.source_stamp(cap)
    docs, _ = ci.extract_docs(cap, "r1")
    (cap / "model-calls.jsonl").write_text("{}\n")

    result = ci.index_docs(conn, "r1", docs, capsule_dir=cap, stamp=stamp)

    assert (result.changed, result.doc_count) == (True, 0)
    assert conn.execute("SELECT COUNT(*) FROM capsule_docs").fetchone()[0] == 0
    # Not read, so a search has to say its results are incomplete.
    assert _state(conn, "r1") == (0, 1)


def test_a_delete_counts_the_removal_and_the_scrub_covers_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capsule(tmp_path, "r1", SECRET)
    _capsule(tmp_path, "r2", "nothing")
    conn = sqlite3.connect(tmp_path / "registry.db")
    ci.reindex(conn, tmp_path)

    def rebuild(conn: sqlite3.Connection) -> None:
        raise AssertionError("a delete or its scrub rebuilt the whole index")

    with monkeypatch.context() as during:
        during.setattr(ci, "compact_index", rebuild)
        assert ci.delete_run(conn, "r1") > 0
        assert ci.delete_run(conn, "r1") == 0
        assert ci.scrub_needed(conn)

        ci.scrub_database(conn)

    assert not ci.scrub_needed(conn)
    assert ci.search_content(conn, SECRET, create=False) == []
    assert ci.search_content(conn, "invoice", create=False)


def test_a_failed_scrub_stays_due(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _capsule(tmp_path, "r1", SECRET)
    conn = sqlite3.connect(tmp_path / "registry.db")
    ci.reindex(conn, tmp_path)
    ci.delete_run(conn, "r1")

    with monkeypatch.context() as full:

        def no_room(conn: sqlite3.Connection) -> None:
            raise sqlite3.OperationalError("database or disk is full")

        full.setattr(ci, "merge_out_removed", no_room)
        with pytest.raises(sqlite3.OperationalError):
            ci.scrub_database(conn)

    assert ci.scrub_needed(conn)


def test_a_reindex_stopped_before_its_scrub_is_finished_by_the_next(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _indexed(home)
    for name in ("capsule.yaml", "model-calls.jsonl"):
        (cap / name).write_text((cap / name).read_text().replace(SECRET, "gone"))

    with monkeypatch.context() as stopped:

        def interrupted(conn: sqlite3.Connection, **_: object) -> None:
            raise KeyboardInterrupt

        stopped.setattr(ci, "scrub_database", interrupted)
        assert CliRunner().invoke(app, ["search", "--reindex"]).exit_code != 0
    with closing(sqlite3.connect(home / "registry.db")) as conn:
        assert ci.scrub_needed(conn)

    result = CliRunner().invoke(app, ["search", "--reindex"])

    assert result.exit_code == 0, result.output
    with closing(sqlite3.connect(home / "registry.db")) as conn:
        assert not ci.scrub_needed(conn)


def test_the_merge_finishes_while_other_runs_are_indexed(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = home / "capsules"
    words = " ".join(f"word{n}" for n in range(400))
    _capsule(store, "run-secret", f"{words} {SECRET} {words}")
    for n in range(20):
        _capsule(store, f"run-{n}", words)
    conn = connect_sqlite(home / "registry.db")
    ensure_runs_cache(conn)  # the search below does not create it
    for cap in sorted(store.iterdir()):
        ci.index_capsule(conn, cap, cap.name)
    assert ci.delete_run(conn, "run-secret") > 0
    monkeypatch.setattr(ci, "_MERGE_PAGES", 1)  # many steps, so writers get between them
    added: list[str] = []

    def another_writer(_seconds: float) -> None:
        if len(added) < 30:
            added.append(f"late-{len(added)}")
            cap = _capsule(store, added[-1], words)
            with closing(connect_sqlite(home / "registry.db")) as other:
                ci.index_capsule(other, cap, added[-1])

    monkeypatch.setattr(
        ci, "time", SimpleNamespace(monotonic=time.monotonic, sleep=another_writer)
    )
    ci.scrub_database(conn)

    assert added
    assert not ci.scrub_needed(conn)
    assert ci.search_content(conn, SECRET, create=False) == []
    conn.execute("INSERT INTO capsule_fts(capsule_fts, rank) VALUES('integrity-check', 1)")
    conn.close()


def test_a_reindex_lets_another_writer_in_while_it_reads(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.serve import capsule_loader

    for n in range(3):
        _capsule(home / "capsules", f"run-{n}", "nothing")
    real = capsule_loader.load_manifest_for_index
    reads: list[Path] = []

    def while_reading(capsule: Path) -> object:
        with closing(sqlite3.connect(home / "registry.db", timeout=0)) as other:
            other.execute("BEGIN IMMEDIATE")  # raises if the reindex holds the lock
            other.rollback()
        reads.append(capsule)
        return real(capsule)

    monkeypatch.setattr(capsule_loader, "load_manifest_for_index", while_reading)

    for args in (["search", "--reindex"], ["search", "--reindex", "--all"]):
        result = CliRunner().invoke(app, args)
        assert result.exit_code == 0, result.output
    assert reads


def _listed(home: Path) -> set[str]:
    with closing(sqlite3.connect(home / "registry.db")) as conn:
        return {row[0] for row in conn.execute("SELECT run_id FROM runs_cache")}


def _list_elsewhere(home: Path) -> None:
    """A row of another capsule directory, which is not there now."""
    with closing(sqlite3.connect(home / "registry.db")) as conn:
        conn.execute(
            "INSERT INTO runs_cache (run_id, capsule_path) VALUES (?, ?)",
            ("run-elsewhere", str(home / "other-store" / "run-elsewhere")),
        )
        conn.commit()


def test_reindex_takes_a_removed_capsule_out_of_the_runs_list(home: Path) -> None:
    cap = _indexed(home)
    _list_elsewhere(home)
    shutil.rmtree(cap)

    result = CliRunner().invoke(app, ["search", "--reindex"])

    assert result.exit_code == 0, result.output
    assert "removed 1 stale run(s)" in result.stdout
    assert _listed(home) == {f"run-{n}" for n in range(5)} | {"run-elsewhere"}


def test_a_full_reindex_takes_the_command_of_a_removed_capsule_out_of_the_files(
    home: Path,
) -> None:
    shutil.rmtree(_indexed(home))

    result = CliRunner().invoke(app, ["search", "--reindex", "--all"])

    assert result.exit_code == 0, result.output
    assert _files_holding_the_secret(home) == []


def test_the_runs_list_is_kept_when_the_capsule_directory_cannot_be_listed(home: Path) -> None:
    _indexed(home)
    (home / "capsules").rename(home / "unmounted")

    with closing(get_connection(home / "registry.db")) as conn:
        assert prune_gone_runs_under(conn, home / "capsules") == set()

    assert "run-secret" in _listed(home)


@pytest.mark.parametrize("opener", [connect_sqlite, get_connection], ids=["helper", "registry"])
def test_every_writer_zeroes_what_it_frees(
    home: Path, opener: Callable[[Path], sqlite3.Connection]
) -> None:
    with closing(opener(home / "registry.db")) as conn:
        assert conn.execute("PRAGMA secure_delete").fetchone()[0] == 1


def _state(conn: sqlite3.Connection, run_id: str) -> tuple[int, int] | None:
    row = conn.execute(
        "SELECT doc_count, skipped FROM capsule_index_state WHERE run_id = ?", (run_id,)
    ).fetchone()
    return None if row is None else (row[0], row[1])


def _redact_files(capsule: Path) -> None:
    for path in capsule.iterdir():
        path.write_text(path.read_text().replace(SECRET, "gone"))


def _with_lineage(capsule: Path, run_id: str, note: str) -> None:
    edge = {
        "schema_version": "0.1.0",
        "edge_id": f"edge-{run_id}",
        "edge_type": "consumed",
        "source": {"kind": "run", "run_id": run_id},
        "target": {"kind": "asset", "asset_ref": "summarizer@1", "note": note},
        "direction": "source_to_target",
        "created_at": "2026-12-01T10:00:00Z",
        "emitter": {"name": "novafabric", "version": "test"},
        "capsule_run_id": run_id,
    }
    (capsule / "lineage.jsonl").write_text(json.dumps(edge) + "\n")


def _lineage_text(home: Path) -> str:
    with sqlite3.connect(home / "registry.db") as conn:
        rows = conn.execute(
            "SELECT payload FROM lineage_nodes UNION ALL SELECT payload FROM lineage_edges"
        ).fetchall()
    return "\n".join(row[0] for row in rows)


def _indexed_with_lineage(home: Path) -> Path:
    cap = _indexed(home)
    _with_lineage(cap, "run-secret", SECRET)
    assert not index_capsule_lineage(cap, db_path=home / "registry.db").skipped
    assert SECRET in _lineage_text(home)
    return cap


def test_a_second_redaction_clears_the_lineage_the_first_could_not(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _indexed_with_lineage(home)
    _redact_files(cap)

    with monkeypatch.context() as locked:

        def busy(*args: object, **kwargs: object) -> str:
            raise sqlite3.OperationalError("database is locked")

        locked.setattr(LineageStore, "_resolve_node_id", busy)
        assert forget_redacted_text(cap, "run-secret") == [str(home / "registry.db")]
    # Removed and written in one transaction, so the failure kept the rows.
    assert SECRET in _lineage_text(home)

    assert forget_redacted_text(cap, "run-secret") == []

    assert SECRET not in _lineage_text(home)
    assert "summarizer@1" in _lineage_text(home)


def test_lineage_that_cannot_be_imported_any_more_is_removed(home: Path) -> None:
    cap = _indexed_with_lineage(home)
    _redact_files(cap)
    (cap / "lineage.jsonl").write_text("not json\n")

    assert forget_redacted_text(cap, "run-secret") == []

    assert SECRET not in _lineage_text(home)


@pytest.mark.parametrize("listed", [True, False], ids=["listed", "not-listed"])
@pytest.mark.parametrize("name", ["copy-of-run", "run-secret"])
def test_redacting_a_copy_leaves_the_original_in_search_and_lineage(
    home: Path, listed: bool, name: str
) -> None:
    cap = _indexed_with_lineage(home)
    if not listed:
        with sqlite3.connect(home / "registry.db") as conn:
            conn.execute("DELETE FROM runs_cache")
    copy = home / "share" / name
    shutil.copytree(cap, copy)
    _redact_files(copy)

    assert forget_redacted_text(copy, "run-secret") == []

    assert SECRET in _lineage_text(home)
    with sqlite3.connect(home / "registry.db") as conn:
        found = ci.search_content(conn, SECRET, create=False)
    assert {hit.run_id for hit in found} == {"run-secret"}


def test_a_copy_that_was_never_indexed_stays_so_after_its_redaction(home: Path) -> None:
    cap = _indexed(home)
    copy = home / "capsules" / "copy-of-run"
    shutil.copytree(cap, copy)
    assert CliRunner().invoke(app, ["search", "--reindex"]).exit_code == 0
    _redact_files(copy)

    assert forget_redacted_text(copy, "run-secret") == []

    with sqlite3.connect(home / "registry.db") as conn:
        assert _state(conn, "copy-of-run") == (0, 1)
        found = ci.search_content(conn, "invoice", create=False)
    assert "copy-of-run" not in {hit.run_id for hit in found}


@pytest.mark.parametrize("why", ["read", "unreadable", "indexing-off"])
def test_a_run_marked_not_indexed_is_read_or_stays_marked(
    home: Path, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    cap = _indexed(home)
    with sqlite3.connect(home / "registry.db") as conn:
        ci.mark_unindexed(conn, "run-secret")
    _redact_files(cap)
    if why == "unreadable":

        def boom(*args: object, **kwargs: object) -> None:
            raise OSError("unreadable")

        monkeypatch.setattr("novafabric.registry.redaction_purge.index_capsule", boom)
    elif why == "indexing-off":
        monkeypatch.setenv("NOVA_CONTENT_INDEX", "off")

    assert forget_redacted_text(cap, "run-secret") == []

    with sqlite3.connect(home / "registry.db") as conn:
        state = _state(conn, "run-secret")
    assert state is not None
    assert (state[0] > 0, state[1]) == ((True, 0) if why == "read" else (False, 1))


def _listed_and_indexed(home: Path) -> Path:
    """An indexed capsule that lists its files, ``scores.jsonl`` among them."""
    cap = _capsule(home / "capsules", "run-secret", SECRET)
    (cap / "scores.jsonl").write_text("")
    manifest = yaml.safe_load((cap / "capsule.yaml").read_text())
    manifest["evidence_digests"] = evidence_digests(cap)
    (cap / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    result = CliRunner().invoke(app, ["search", "--reindex"])
    assert result.exit_code == 0, result.output
    assert _files_holding_the_secret(home)
    return cap


def _post_redact(home: Path) -> tuple[int, dict[str, object]]:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    token = "test-token-" + "0123456789abcdef"
    api = create_app(
        token=token, capsule_dir=home / "capsules", db_path=home / "registry.db", static_dir=None
    )
    headers = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {token}"}
    with TestClient(api) as client:
        response = client.post(
            "/api/runs/run-secret/redact", headers=headers, json={"confirmed": True}
        )
    return response.status_code, response.json()


def _lock_is_free(capsule: Path) -> bool:
    """Whether another thread can take the capsule's lock now."""
    got: list[bool] = []

    def take() -> None:
        try:
            with score_turn(capsule, wait_s=0.1):
                got.append(True)
        except ScoreTurnBusyError:
            got.append(False)

    other = threading.Thread(target=take)
    other.start()
    other.join()
    return got == [True]


def _busy(conn: sqlite3.Connection, **_: object) -> None:
    raise sqlite3.OperationalError("database is locked")


def test_a_score_written_under_the_registry_lock_does_not_stop_the_purge(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An annotation submit holds registry.db and then waits for the capsule's lock."""
    pytest.importorskip("fcntl")
    from novafabric.cli import redact

    cap = _listed_and_indexed(home)
    score = Score(
        subject="sha256:" + "a" * 64,
        name="quality",
        value=1.0,
        value_type=ScoreValueType.NUMERIC,
        source=ScoreSource.CODE,
        evaluator_id="ev",
        eval_card_digest="sha256:" + "c" * 64,
    )
    holding = threading.Event()
    failures: list[Exception] = []

    def submit() -> None:
        try:
            with closing(connect_sqlite(home / "registry.db")) as conn:
                conn.execute("BEGIN IMMEDIATE")
                holding.set()
                append_score(cap / "scores.jsonl", score)
                conn.rollback()
        except Exception as exc:  # noqa: BLE001 - shown by the assertion below
            failures.append(exc)

    writer = threading.Thread(target=submit)
    write_proof = redact._write_proof

    def then_a_submit_starts(path: Path, proof: dict[str, object]) -> None:
        write_proof(path, proof)
        writer.start()
        assert holding.wait(5)

    monkeypatch.setattr(redact, "_write_proof", then_a_submit_starts)

    result = CliRunner().invoke(app, ["redact", str(cap)])
    assert holding.is_set(), result.output
    writer.join(30)

    assert result.exit_code == 0, result.output
    assert not writer.is_alive() and failures == []
    assert score.score_id in (cap / "scores.jsonl").read_text()
    assert stale_entries(cap) == ()
    with closing(sqlite3.connect(home / "registry.db")) as conn:
        assert ci.search_content(conn, SECRET, create=False) == []
        assert TRACE not in "\n".join(conn.iterdump()).lower().encode()


@pytest.mark.parametrize("by", ["cli", "server"])
def test_the_databases_are_cleared_with_the_capsule_lock_released(
    home: Path, monkeypatch: pytest.MonkeyPatch, by: str
) -> None:
    pytest.importorskip("fcntl")
    cap = _listed_and_indexed(home)
    seen: list[tuple[bool, tuple[str, ...]]] = []

    def look(*args: object, **kwargs: object) -> list[str]:
        seen.append((_lock_is_free(cap), stale_entries(cap)))
        return forget_redacted_text(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("novafabric.registry.redaction_purge.forget_redacted_text", look)

    if by == "cli":
        result = CliRunner().invoke(app, ["redact", str(cap)])
        assert result.exit_code == 0, result.output
    else:
        assert _post_redact(home)[0] == 200

    # Once, with the lock free and the rewritten files already listed again.
    assert seen == [(True, ())]


def test_the_index_holds_the_capsule_as_the_redaction_left_it(home: Path) -> None:
    cap = _listed_and_indexed(home)

    result = CliRunner().invoke(app, ["redact", str(cap)])

    assert result.exit_code == 0, result.output
    with closing(sqlite3.connect(home / "registry.db")) as conn:
        row = conn.execute(
            "SELECT source_stamp FROM capsule_index_state WHERE run_id = 'run-secret'"
        ).fetchone()
    # Another stamp would make the next reindex read the run again.
    assert row == (ci.source_stamp(cap),)


def test_an_interrupted_purge_leaves_the_files_listed_and_says_so(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    audit_log = tmp_path / "audit.jsonl"
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(audit_log))
    cap = _listed_and_indexed(home)

    def interrupted(conn: sqlite3.Connection, **_: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr("novafabric.registry.redaction_purge.scrub_database", interrupted)

    result = CliRunner().invoke(app, ["redact", str(cap)])

    assert result.exit_code != 0, result.output
    assert stale_entries(cap) == ()
    assert "clearing the copies of the earlier text did not finish" in result.stderr
    assert "no new redaction proof" not in result.stderr
    assert '"derived_copies_cleared":false' in audit_log.read_text().splitlines()[-1]


@pytest.mark.parametrize("fails", ["relist", "_write_proof"])
def test_a_redaction_that_fails_still_says_what_was_not_cleared(
    home: Path, monkeypatch: pytest.MonkeyPatch, fails: str
) -> None:
    cap = _listed_and_indexed(home)

    def full(*_: object, **__: object) -> None:
        raise RelistError("disk full") if fails == "relist" else OSError("disk full")

    monkeypatch.setattr(f"novafabric.cli.redact.{fails}", full)
    monkeypatch.setattr("novafabric.registry.redaction_purge.scrub_database", _busy)

    result = CliRunner().invoke(app, ["redact", str(cap)])

    assert result.exit_code == 1, result.output
    said = "was not updated" if fails == "relist" else "no new redaction proof"
    assert said in result.stdout + result.stderr
    # The command's own line, not only the logged warning.
    assert "Stop what is using it" in result.stderr
    assert "registry.db" in result.stderr


@pytest.mark.parametrize(
    ("fails", "cleared"),
    [
        ("novafabric.capsule._relist.matching_entries", 0),
        ("novafabric.capsule._relist.explained_by_redaction", 0),
        ("novafabric.cli.redact._write_proof", 1),
    ],
    ids=["listing-the-files", "reading-the-earlier-proof", "during-the-writes"],
)
def test_the_server_clears_the_copies_only_once_the_writes_began(
    home: Path, monkeypatch: pytest.MonkeyPatch, fails: str, cleared: int
) -> None:
    from novafabric.serve import audit

    _listed_and_indexed(home)
    calls: list[object] = []

    def full(*_: object, **__: object) -> None:
        raise OSError("disk full")

    def spy(*args: object, **_: object) -> list[str]:
        calls.append(args)
        return []

    monkeypatch.setattr(fails, full)
    monkeypatch.setattr("novafabric.registry.redaction_purge.forget_redacted_text", spy)

    status, body = _post_redact(home)

    assert status == 500
    assert len(calls) == cleared
    detail = str(body["detail"])
    entry = audit.read_recent(1)[0]
    assert entry["result"] == "error"
    if cleared:
        assert "may be partly redacted" in detail
        assert entry["extra"] == {"derived_copies_cleared": True}
    else:
        assert "Nothing was redacted or rewritten" in detail
        assert "partly redacted" not in detail
        assert "nothing was written" in entry["error"]
        assert "extra" not in entry


@pytest.mark.parametrize("busy", [True, False], ids=["copies-left", "copies-cleared"])
def test_the_server_says_what_became_of_the_copies_when_the_writes_stop(
    home: Path, monkeypatch: pytest.MonkeyPatch, busy: bool
) -> None:
    from novafabric.serve import audit

    _listed_and_indexed(home)

    def full(*_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("novafabric.cli.redact._write_proof", full)
    if busy:
        monkeypatch.setattr("novafabric.registry.redaction_purge.scrub_database", _busy)

    status, body = _post_redact(home)

    assert status == 500
    detail = str(body["detail"])
    assert ("Earlier text may also remain" in detail) is busy
    assert ("were updated to match the files" in detail) is not busy
    # No path of the server's in the answer.
    assert str(home) not in detail
    assert audit.read_recent(1)[0]["extra"] == {"derived_copies_cleared": not busy}


def test_the_server_records_the_purge_when_listing_the_files_fails(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.serve import audit

    _listed_and_indexed(home)

    def broken(*_: object, **__: object) -> None:
        raise OSError("disk full")

    # Not a RelistError, which the route answers as a redaction that succeeded.
    monkeypatch.setattr("novafabric.capsule._relist.relist", broken)

    status, _body = _post_redact(home)

    assert status == 500
    assert audit.read_recent(1)[0]["extra"] == {"derived_copies_cleared": True}


def test_the_copies_left_are_named_when_the_audit_log_cannot_take_the_entry(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _listed_and_indexed(home)

    def refuse(*_: object, **__: object) -> None:
        raise OSError("read-only file system")

    monkeypatch.setattr("novafabric.audit._log.AuditLog.append", refuse)
    monkeypatch.setattr("novafabric.registry.redaction_purge.scrub_database", _busy)

    result = CliRunner().invoke(app, ["redact", str(cap)])

    assert result.exit_code == 1, result.output
    assert "did not take the entry" in result.stderr
    assert "the capsule is redacted" in result.stderr
    assert "registry.db" in result.stderr
    said = result.stderr
    assert said.index("the capsule is redacted") < said.index("did not take the entry")

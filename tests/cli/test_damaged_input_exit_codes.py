"""A damaged or missing input is an error: no traceback, no report of success."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()


def test_export_blob_refuses_a_missing_capsule_dir(tmp_path: Path) -> None:
    dest = tmp_path / "out"

    result = runner.invoke(
        app,
        ["export-blob", "--dest", str(dest), "--capsule-dir", str(tmp_path / "missing")],
    )

    assert result.exit_code == 1, result.output
    assert "Error:" in result.output
    assert not dest.exists()


def test_kg_audit_of_a_missing_store_is_not_a_clean_audit(tmp_path: Path) -> None:
    pytest.importorskip("kuzu")
    path = tmp_path / "missing.kuzu"

    result = runner.invoke(app, ["kg", "audit", "--path", str(path)])

    assert result.exit_code == 1, result.output
    assert "No issues detected" not in result.output
    assert not path.exists()


def test_usage_reconcile_refuses_a_missing_capsule_dir(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "server", "usage", "reconcile", "--apply",
            "--capsule-dir", str(tmp_path / "missing"),
            "--db-path", str(tmp_path / "usage.db"),
        ],
    )

    assert result.exit_code == 1, result.output
    assert "not a directory" in result.output
    assert not (tmp_path / "usage.db").exists()


@pytest.mark.parametrize("content", [b"{not: [yaml\n", bytes(range(256))])
def test_redact_reports_a_damaged_capsule_yaml(tmp_path: Path, content: bytes) -> None:
    (tmp_path / "capsule.yaml").write_bytes(content)

    result = runner.invoke(app, ["redact", str(tmp_path)])

    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)
    assert not (tmp_path / "redaction-proof.json").exists()


@pytest.mark.parametrize("content", [None, b"", b"{not: [yaml\n", b"- 1\n", bytes(range(256))])
def test_hipaa_proof_needs_a_readable_manifest(tmp_path: Path, content: bytes | None) -> None:
    capsule = tmp_path / "cap"
    capsule.mkdir()
    if content is not None:
        (capsule / "capsule.yaml").write_bytes(content)
    out = tmp_path / "proof.json"

    result = runner.invoke(app, ["export-hipaa-proof", str(capsule), "--output", str(out)])

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert not out.exists()


@pytest.mark.parametrize("explicit", [False, True])
def test_kg_audit_without_a_built_graph(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, explicit: bool
) -> None:
    pytest.importorskip("kuzu")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NOVA_KG_PATH", raising=False)
    args = ["--path", str(tmp_path / "missing.kuzu")] if explicit else []

    result = runner.invoke(app, ["kg", "audit", *args])

    assert result.exit_code == (1 if explicit else 0), result.output
    assert "No issues detected" not in result.output
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("command", [["status"], ["query", "agent-a"]])
def test_kg_reads_refuse_a_named_missing_store(tmp_path: Path, command: list[str]) -> None:
    pytest.importorskip("kuzu")
    path = tmp_path / "missing.kuzu"

    result = runner.invoke(app, ["kg", *command, "--path", str(path)])

    assert result.exit_code == 1, result.output
    assert not path.exists()


@pytest.mark.parametrize(
    "command",
    [
        ["migrate-schema", "--capsule-dir"],
        ["retention", "plan", "--registry", "r", "--capsule-dir"],
        ["retention", "apply", "--registry", "r", "--yes", "--capsule-dir"],
        ["retention", "status", "--registry", "r", "--capsule-dir"],
        ["run", "lineage", "01ARZ3NDEKTSV4RRFFQ69G5FAV", "--spool-dir"],
        ["eval", "score", "list", "--capsule"],
        ["eval", "score", "list", "--scores-file"],
        ["export-model-independence", "--model", "m", "--capsule-id", "c", "--data-dir"],
    ],
)
def test_a_named_missing_path_is_an_error(tmp_path: Path, command: list[str]) -> None:
    result = runner.invoke(app, [*command, str(tmp_path / "missing")])

    assert result.exit_code == 2, result.output
    assert not (tmp_path / "missing").exists()


@pytest.mark.parametrize(
    ("command", "content"),
    [
        (["cost", "attribute"], bytes(range(256))),
        (["query", "--query-file"], bytes(range(256))),
        (["lineage", "import"], b"x"),
        (["eval", "card", "sign"], None),
        (["eval", "card", "register"], b"{not json"),
        (["eval", "suite-chain", "verify"], "directory"),
        (["kg", "init", "--path"], b"not a database"),
        (["lineage-store", "migrate"], b"not parquet"),
        (["kg", "ingest", "--path", "g.kuzu", "--source"], b""),
    ],
)
def test_a_bad_input_file_ends_without_a_traceback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: list[str],
    content: bytes | str | None,
) -> None:
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "input"
    if content == "directory":
        target.mkdir()
    elif isinstance(content, bytes):
        target.write_bytes(content)

    result = runner.invoke(app, [*command, str(target)])

    assert result.exit_code in (1, 2), result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)


@pytest.mark.parametrize(
    "command", [["export-compliance", "genai-profile"], ["suggest-register"]]
)
def test_a_capsule_yaml_that_is_a_list_is_not_a_traceback(
    tmp_path: Path, command: list[str]
) -> None:
    (tmp_path / "capsule.yaml").write_text("- 1\n- 2\n")

    result = runner.invoke(app, [*command, str(tmp_path)])

    assert result.exception is None or isinstance(result.exception, SystemExit), result.output

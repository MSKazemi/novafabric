from __future__ import annotations

import json
from pathlib import Path

import pytest

from novafabric.registry.service import register_asset
from novafabric.report.generator import generate_report
from novafabric.spec.validator import validate_spec

# ---------------------------------------------------------------------------
# Report generator — Markdown
# ---------------------------------------------------------------------------


def test_markdown_report_has_inventory_header(
    tmp_db: Path, fixtures_dir: Path
) -> None:
    spec = validate_spec(fixtures_dir / "valid_model.yaml")
    register_asset(spec, fixtures_dir / "valid_model.yaml", db_path=tmp_db)

    report = generate_report("markdown", db_path=tmp_db)
    assert "# NovaFabric Asset Inventory" in report


def test_markdown_report_groups_by_asset_type(
    tmp_db: Path, fixtures_dir: Path
) -> None:
    for fname in ("valid_model.yaml", "valid_agent.yaml", "valid_prompt.yaml"):
        spec = validate_spec(fixtures_dir / fname)
        register_asset(spec, fixtures_dir / fname, db_path=tmp_db)

    report = generate_report("markdown", db_path=tmp_db)
    assert "## Agents" in report or "## Agent" in report.lower()
    assert "## Models" in report or "## Model" in report.lower()
    assert "## Prompts" in report or "## Prompt" in report.lower()
    assert "fraud-model" in report
    assert "kube-rca-agent" in report


def test_markdown_report_contains_asset_name_and_version(
    tmp_db: Path, fixtures_dir: Path
) -> None:
    spec = validate_spec(fixtures_dir / "valid_model.yaml")
    register_asset(spec, fixtures_dir / "valid_model.yaml", db_path=tmp_db)

    report = generate_report("markdown", db_path=tmp_db)
    assert "fraud-model" in report
    assert "1.0.0" in report


def test_markdown_report_empty_registry(tmp_db: Path) -> None:
    report = generate_report("markdown", db_path=tmp_db)
    assert "# NovaFabric Asset Inventory" in report
    # No asset rows — just the header
    assert "fraud-model" not in report


# ---------------------------------------------------------------------------
# Report generator — JSON
# ---------------------------------------------------------------------------


def test_json_report_is_valid_json(
    tmp_db: Path, fixtures_dir: Path
) -> None:
    spec = validate_spec(fixtures_dir / "valid_model.yaml")
    register_asset(spec, fixtures_dir / "valid_model.yaml", db_path=tmp_db)

    report = generate_report("json", db_path=tmp_db)
    data = json.loads(report)
    assert isinstance(data, list)
    assert len(data) == 1


def test_json_report_contains_asset_fields(
    tmp_db: Path, fixtures_dir: Path
) -> None:
    spec = validate_spec(fixtures_dir / "valid_model.yaml")
    register_asset(spec, fixtures_dir / "valid_model.yaml", db_path=tmp_db)

    report = generate_report("json", db_path=tmp_db)
    data = json.loads(report)
    asset = data[0]
    assert asset["name"] == "fraud-model"
    assert asset["version"] == "1.0.0"
    assert asset["asset_type"] == "model"
    assert asset["status"] == "development"


def test_json_report_excludes_spec_json_field(
    tmp_db: Path, fixtures_dir: Path
) -> None:
    spec = validate_spec(fixtures_dir / "valid_model.yaml")
    register_asset(spec, fixtures_dir / "valid_model.yaml", db_path=tmp_db)

    report = generate_report("json", db_path=tmp_db)
    data = json.loads(report)
    assert "spec_json" not in data[0]


def test_json_report_multiple_assets(
    tmp_db: Path, fixtures_dir: Path
) -> None:
    for fname in ("valid_model.yaml", "valid_agent.yaml"):
        spec = validate_spec(fixtures_dir / fname)
        register_asset(spec, fixtures_dir / fname, db_path=tmp_db)

    report = generate_report("json", db_path=tmp_db)
    data = json.loads(report)
    assert len(data) == 2
    names = {a["name"] for a in data}
    assert "fraud-model" in names
    assert "kube-rca-agent" in names


def test_report_works_without_network(
    tmp_db: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Report must work offline — no HTTP calls, only SQLite."""
    import socket

    def no_network(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise OSError("network disabled")

    monkeypatch.setattr(socket, "getaddrinfo", no_network)

    spec = validate_spec(fixtures_dir / "valid_model.yaml")
    register_asset(spec, fixtures_dir / "valid_model.yaml", db_path=tmp_db)

    report = generate_report("markdown", db_path=tmp_db)
    assert "fraud-model" in report


# ---------------------------------------------------------------------------
# git adapter
# ---------------------------------------------------------------------------


def test_git_adapter_returns_sha_or_none() -> None:
    from novafabric.adapters.git import get_head_sha

    result = get_head_sha()
    assert result is None or (isinstance(result, str) and len(result) == 40)


def test_git_adapter_safe_fallback_outside_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In a non-git directory, must return None without raising."""
    import subprocess

    from novafabric.adapters.git import get_head_sha

    def fake_run(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise FileNotFoundError("git not found")

    monkeypatch.setattr(subprocess, "run", fake_run)
    result = get_head_sha()
    assert result is None


# ---------------------------------------------------------------------------
# mlflow adapter stub
# ---------------------------------------------------------------------------


def test_mlflow_adapter_returns_none_without_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MLFLOW_TRACKING_URI", raising=False)
    from novafabric.adapters.mlflow import validate_run_id

    result = validate_run_id("some-run-id")
    assert result is None


def test_mlflow_adapter_returns_none_unchecked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A tracking URI does not make an id valid: nothing looks the run up.
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://localhost:5000")
    from novafabric.adapters.mlflow import validate_run_id

    result = validate_run_id("some-run-id")
    assert result is None


# ---------------------------------------------------------------------------
# langfuse adapter stub
# ---------------------------------------------------------------------------


def test_langfuse_adapter_returns_none_without_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("LANGFUSE_BASE_URL", raising=False)
    monkeypatch.delenv("LANGFUSE_HOST", raising=False)
    from novafabric.adapters.langfuse import resolve_prompt_uri

    result = resolve_prompt_uri("langfuse://my-prompt")
    assert result is None


def test_langfuse_adapter_returns_uri_with_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LANGFUSE_HOST", "https://cloud.langfuse.com")
    from novafabric.adapters.langfuse import resolve_prompt_uri

    uri = "langfuse://my-prompt"
    result = resolve_prompt_uri(uri)
    assert result == uri


def test_langfuse_adapter_reads_current_base_url_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("LANGFUSE_HOST", raising=False)
    monkeypatch.setenv("LANGFUSE_BASE_URL", "http://localhost:3000")
    from novafabric.adapters.langfuse import resolve_prompt_uri

    uri = "langfuse://my-prompt"
    assert resolve_prompt_uri(uri) == uri


# ---------------------------------------------------------------------------
# Report generator — HTML + PDF (ADR-0201)
# ---------------------------------------------------------------------------


def test_html_report_self_contained_with_chart(
    tmp_db: Path, fixtures_dir: Path
) -> None:
    for fname in ("valid_model.yaml", "valid_agent.yaml"):
        spec = validate_spec(fixtures_dir / fname)
        register_asset(spec, fixtures_dir / fname, db_path=tmp_db)

    html = generate_report("html", db_path=tmp_db)
    assert html.startswith("<!DOCTYPE html>")
    assert "NovaFabric Asset Inventory" in html
    assert "<svg" in html  # assets-by-type bar chart
    assert "report-data" in html  # embedded canonical JSON
    for scheme in ("http://", "https://"):
        assert scheme not in html  # self-contained, no external requests
    assert "fraud-model" in html


def test_html_report_empty_registry_no_chart(tmp_db: Path) -> None:
    html = generate_report("html", db_path=tmp_db)
    assert "<svg" not in html
    assert "no rows matched" in html


def test_pdf_report_hint_without_weasyprint(
    tmp_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import builtins

    from novafabric.report.generator import generate_report_pdf

    real_import = builtins.__import__

    def _no_weasyprint(name, *args, **kwargs):  # type: ignore[no-untyped-def]
        if name == "weasyprint":
            raise ImportError("absent")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _no_weasyprint)
    with pytest.raises(RuntimeError, match=r"novafabric\[compliance\]"):
        generate_report_pdf(db_path=tmp_db)


def _weasyprint_import_raises(
    monkeypatch: pytest.MonkeyPatch, error: BaseException
) -> None:
    import builtins

    real_import = builtins.__import__

    def _fake(name, *args, **kwargs):  # type: ignore[no-untyped-def]
        if name == "weasyprint":
            raise error
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _fake)


def test_pdf_report_names_missing_system_libraries(
    tmp_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """WeasyPrint installed without Pango raises OSError while it is imported (it dlopens
    the libraries at module level); that escaped `except ImportError` as a traceback."""
    from novafabric.report.generator import generate_report_pdf

    _weasyprint_import_raises(
        monkeypatch, OSError("cannot load library 'gobject-2.0-0': no such file")
    )
    with pytest.raises(RuntimeError) as info:
        generate_report_pdf(db_path=tmp_db)
    message = str(info.value)
    assert "Pango" in message
    assert "gobject-2.0-0" in message
    assert "--format html" in message
    assert isinstance(info.value.__cause__, OSError)


def test_pdf_report_missing_module_still_gives_the_pip_hint(
    tmp_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.report.generator import generate_report_pdf

    # ModuleNotFoundError is both an ImportError and not an OSError: the pip hint applies.
    _weasyprint_import_raises(monkeypatch, ModuleNotFoundError("No module named 'weasyprint'"))
    with pytest.raises(RuntimeError, match=r"novafabric\[compliance\]"):
        generate_report_pdf(db_path=tmp_db)


def test_pdf_report_other_import_errors_are_not_swallowed(
    tmp_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.report.generator import generate_report_pdf

    _weasyprint_import_raises(monkeypatch, ValueError("unrelated bug"))
    with pytest.raises(ValueError, match="unrelated bug"):
        generate_report_pdf(db_path=tmp_db)


def test_cli_pdf_with_missing_system_libraries_exits_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from novafabric.cli.main import app

    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(tmp_path / "test.db"))
    _weasyprint_import_raises(monkeypatch, OSError("cannot load library 'pango-1.0-0'"))
    out = tmp_path / "inventory.pdf"
    result = CliRunner().invoke(app, ["report", "--format", "pdf", "-o", str(out)])
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "Pango" in result.output
    assert not out.exists()


def test_pdf_report_bytes_when_weasyprint_present(
    tmp_db: Path, fixtures_dir: Path
) -> None:
    pytest.importorskip("weasyprint")
    from novafabric.report.generator import generate_report_pdf

    spec = validate_spec(fixtures_dir / "valid_model.yaml")
    register_asset(spec, fixtures_dir / "valid_model.yaml", db_path=tmp_db)
    pdf = generate_report_pdf(db_path=tmp_db)
    assert pdf.startswith(b"%PDF")


# review misc-1-11: asset fields went into the Markdown table raw, so a `|` or a newline in
# a name broke the row and injected headings or links into a report pasted into a PR or wiki.


def _assets(*names: str) -> list[dict[str, object]]:
    return [
        {"name": n, "version": "1.0.0", "status": "development", "asset_type": "model",
         "created_at": "2026-07-01T00:00:00Z", "spec_json": "{}"}
        for n in names
    ]


def test_a_hostile_asset_name_stays_inside_one_table_row(monkeypatch: pytest.MonkeyPatch) -> None:
    import novafabric.report.generator as gen

    monkeypatch.setattr(gen, "list_assets", lambda **kw: _assets("a|b\n# injected heading"))
    report = generate_report("markdown")
    rows = [line for line in report.splitlines() if line.startswith("| ") and "1.0.0" in line]
    assert len(rows) == 1
    assert "\n# injected" not in report
    assert not any(line.startswith("# injected") for line in report.splitlines())
    assert rows[0].count("|") - rows[0].count("\\|") == 5  # four cells => five unescaped pipes


@pytest.mark.parametrize(
    "name", ["[x](javascript:alert(1))", "<img src=x onerror=alert(1)>", "`; rm -rf /", "**bold**"]
)
def test_links_html_and_emphasis_in_a_name_are_neutralised(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    import novafabric.report.generator as gen

    monkeypatch.setattr(gen, "list_assets", lambda **kw: _assets(name))
    row = next(line for line in generate_report("markdown").splitlines() if "1.0.0" in line)
    cell = row.split("|")[1].strip()
    assert cell.startswith("`") and cell.endswith("`"), cell  # a code span renders it literally


def test_ordinary_names_are_unchanged_apart_from_the_code_span(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import novafabric.report.generator as gen

    monkeypatch.setattr(gen, "list_assets", lambda **kw: _assets("fraud-model"))
    assert "| `fraud-model` | `1.0.0` | development |" in generate_report("markdown")

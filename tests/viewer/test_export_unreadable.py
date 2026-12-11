"""The viewer says what it could not read, and fails cleanly on a bad manifest."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.viewer.html import export_capsule_html

runner = CliRunner()


def _page(capsule_dir: Path, tmp_path: Path) -> str:
    out = tmp_path / "page.html"
    export_capsule_html(capsule_dir, out)
    return out.read_text(encoding="utf-8")


def test_skipped_section_is_not_shown_as_none_recorded(
    golden_capsule_dir: Path, tmp_path: Path
) -> None:
    (golden_capsule_dir / "tool-calls.jsonl").write_text("{bad\n", encoding="utf-8")
    html = _page(golden_capsule_dir, tmp_path)
    assert "Tool calls</h2>" in html
    assert '<p class="none">not read' in html
    assert "none recorded" not in html
    assert "Model calls (2)" in html


def test_all_sections_skipped(golden_capsule_dir: Path, tmp_path: Path) -> None:
    for name in ("model-calls.jsonl", "tool-calls.jsonl", "scores.jsonl", "lineage.jsonl"):
        (golden_capsule_dir / name).write_text("{bad\n", encoding="utf-8")
    html = _page(golden_capsule_dir, tmp_path)
    assert html.count('<p class="none">not read') == 4
    assert "none recorded" not in html


def test_non_finite_numbers_are_absent_and_json_stays_valid(
    golden_capsule_dir: Path, tmp_path: Path
) -> None:
    (golden_capsule_dir / "model-calls.jsonl").write_text(
        '{"model_call_id": "m1", "duration_ms": NaN, "gen_ai.usage.input_tokens": Infinity}\n',
        encoding="utf-8",
    )
    (golden_capsule_dir / "scores.jsonl").write_text(
        '{"name": "s", "value": NaN}\n', encoding="utf-8"
    )
    html = _page(golden_capsule_dir, tmp_path)
    match = re.search(r'id="capsule-view-data">\s*(.*?)\s*</script>', html, re.DOTALL)
    assert match is not None

    def _reject(token: str) -> None:
        raise ValueError(token)

    view = json.loads(match.group(1), parse_constant=_reject)
    assert view["model_calls"][0]["latency_ms"] is None
    assert view["model_calls"][0]["input_tokens"] is None
    assert view["scores"][0]["value"] is None


def test_non_mapping_manifest_is_exported_with_a_warning(
    golden_capsule_dir: Path, tmp_path: Path
) -> None:
    (golden_capsule_dir / "capsule.yaml").write_text("- a\n- b\n", encoding="utf-8")
    out = tmp_path / "list.html"
    result = runner.invoke(app, ["export", str(golden_capsule_dir), "--html", "-o", str(out)])
    assert result.exit_code == 0, result.output
    assert "not a mapping" in out.read_text(encoding="utf-8")


@pytest.mark.parametrize("content", [b"run_id: [unclosed\n", b"\xff\xfe\x00"])
def test_unreadable_manifest_exits_1_and_writes_nothing(
    golden_capsule_dir: Path, tmp_path: Path, content: bytes
) -> None:
    (golden_capsule_dir / "capsule.yaml").write_bytes(content)
    out = tmp_path / "bad.html"
    result = runner.invoke(app, ["export", str(golden_capsule_dir), "--html", "-o", str(out)])
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert not out.exists()


def test_unwritable_output_exits_1(golden_capsule_dir: Path, tmp_path: Path) -> None:
    result = runner.invoke(
        app, ["export", str(golden_capsule_dir), "--html", "-o", str(tmp_path)]
    )
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)


def test_dot_writes_beside_the_capsule(
    golden_capsule_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(golden_capsule_dir)
    result = runner.invoke(app, ["export", ".", "--html"])
    assert result.exit_code == 0, result.output
    assert (golden_capsule_dir.parent / f"{golden_capsule_dir.name}.html").exists()
    assert not (golden_capsule_dir / ".html").exists()


def _view_data(html: str) -> dict[str, object]:
    match = re.search(r'id="capsule-view-data">\s*(.*?)\s*</script>', html, re.DOTALL)
    assert match is not None
    data: dict[str, object] = json.loads(match.group(1))
    return data


def test_a_lone_surrogate_in_captured_text_and_title_exports(
    golden_capsule_dir: Path, tmp_path: Path
) -> None:
    (golden_capsule_dir / "tool-calls.jsonl").write_text(
        '{"tool_call_id": "t1", "tool_name": "cut\\ud800"}\n', encoding="utf-8"
    )
    out = tmp_path / "page.html"

    export_capsule_html(golden_capsule_dir, out, title="run \udcff")

    view = _view_data(out.read_text(encoding="utf-8"))
    assert view["title"] == "run \udcff"
    assert "cut\\ud800" in out.read_text(encoding="utf-8")


def test_a_failed_write_keeps_the_earlier_export(
    golden_capsule_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "page.html"
    out.write_text("earlier export", encoding="utf-8")

    def _full(*_args: object, **_kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("novafabric._safe_path.os.replace", _full)
    with pytest.raises(OSError):
        export_capsule_html(golden_capsule_dir, out)

    assert out.read_text(encoding="utf-8") == "earlier export"
    assert [p.name for p in tmp_path.glob("*page.html*")] == ["page.html"]


def test_a_linked_output_is_written_through(golden_capsule_dir: Path, tmp_path: Path) -> None:
    target = tmp_path / "real.html"
    target.write_text("old", encoding="utf-8")
    link = tmp_path / "page.html"
    link.symlink_to(target)

    export_capsule_html(golden_capsule_dir, link)

    assert link.is_symlink()
    assert "capsule-view-data" in target.read_text(encoding="utf-8")


def test_a_score_too_large_for_a_float_is_absent(
    golden_capsule_dir: Path, tmp_path: Path
) -> None:
    (golden_capsule_dir / "scores.jsonl").write_text(
        '{"name": "huge", "value": 1' + "0" * 400 + '}\n{"name": "half", "value": 0.5}\n',
        encoding="utf-8",
    )

    html = _page(golden_capsule_dir, tmp_path)

    scores = _view_data(html)["scores"]
    assert [(s["suite"], s["value"]) for s in scores] == [  # type: ignore[attr-defined]
        ("huge", None),
        ("half", 0.5),
    ]

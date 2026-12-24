"""Recorded or typed text in or above a question cannot style it, hide text or add lines."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

import novafabric.cli.suggest_register as suggest_register
from novafabric._oneline import question_text
from novafabric.cli.main import app
from novafabric.jobs import JobStore
from novafabric.registry import service

runner = CliRunner()

FORGED = "Nothing to do"
#: Markup, a clear-screen sequence, a carriage return, a line break, hidden text and padding.
HOSTILE = (
    f"a[conceal]b[/conceal]\x1b[2K\rc\n{FORGED}\u202e\u200b\u2800" + " " * 90 + f"{FORGED}:warning:"
)
RAW = ("\x1b", "\r", "\u202e", "\u200b", "\u2800", "\u26a0\ufe0f", "   " + FORGED)


def _assert_literal(text: str) -> None:
    """The hostile text is there as typed, and starts no line of its own."""
    assert "[conceal]b[/conceal]\\x1b[2K\\rc\\n" + FORGED in text.replace("\n", "")
    assert [ch for ch in RAW if ch in text] == []
    assert [line for line in text.split("\n") if line.strip(" │┃|").startswith(FORGED)] == []


@pytest.mark.parametrize(("value", "shown"), [
    ("gpt-4o", "gpt-4o"), ("my tool: v2 [x]", "my tool: v2 [x]"), ("caf\u00e9 \u6a21\u578b", "caf\u00e9 \u6a21\u578b"),
    ("a\nb", "a\\nb"), ("a\tb", "a\\tb"), ("a\x1b[1mb", "a\\x1b[1mb"), ("a\u2028b", "a\\u2028b"),
    ("a  b", "a\\x20\\x20b"), (" a ", "\\x20a\\x20"), ("a\u00a0b\u3000c", "a\\xa0b\\u3000c"),
    ("a\u2800b", "a\\u2800b"), ("a\u3164b", "a\\u3164b"), ("", ""), (" ", "\\x20"), (7, "7"),
])
def test_question_text(value: object, shown: str) -> None:
    assert question_text(value) == shown


#: Characters that print as a blank and are no white space to Python, each with a visible one
#: of its script. ``spell_hidden`` keeps some of them beside it.
BLANK_LOOKING = [
    ("\u2800", "\u2801"), ("\u3164", "\u3131"), ("\uffa0", "\uffa1"), ("\u115f", "\u1161"),
    ("\u1160", "\u1100"), ("\U0001d159", "\U0001d15a"), ("\U00013441", "\U00013000"),
    ("\U00013442", "\U00013000"), ("\U00016fe4", "\U00018b00"),
]


@pytest.mark.parametrize(("blank", "visible_one"), BLANK_LOOKING)
def test_a_blank_looking_character_is_spelled_beside_its_own_script(
    blank: str, visible_one: str
) -> None:
    spelled = blank.encode("unicode_escape").decode("ascii")
    for count in (1, 2, 60):
        shown = question_text(f"tool{visible_one}{blank * count}{FORGED}")
        assert shown == f"tool{visible_one}{spelled * count}{FORGED}"


# --------------------------------------------------------------------------- suggest-register


def _suggest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answers: str, name: str = HOSTILE
) -> str:
    capsule = tmp_path / "runs" / "01HOSTILE"
    capsule.mkdir(parents=True)
    call = json.dumps({"tool_name": name, "transport": "local"})
    (capsule / "tool-calls.jsonl").write_text(f"{call}\n{call}\n", encoding="utf-8")
    (capsule / "model-calls.jsonl").write_text("", encoding="utf-8")
    (capsule / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": "01HOSTILE", "command": []}), encoding="utf-8")
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(tmp_path / "reg.db"))
    monkeypatch.setenv("EDITOR", "true")
    result = runner.invoke(
        app,
        ["suggest-register", str(capsule), "--runs-dir", str(tmp_path / "runs"),
         "--output-dir", str(tmp_path / "drafts")],
        input=answers,
    )
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    return result.output


@pytest.mark.parametrize("answers", ["n\n", "y\n", "e\ny\n", "e\nn\n"])
def test_suggest_register_shows_a_captured_name_literally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answers: str
) -> None:
    output = _suggest(tmp_path, monkeypatch, answers)
    assert "Register? [y/n/e(dit)/s(kip)]" in output
    table, _, questions = output.partition("[1/1]")
    assert [ch for ch in RAW if ch in table] == []
    _assert_literal(questions)
    assert "(2 calls, confidence 80%)" in questions


def test_suggest_register_shows_the_padding_of_a_braille_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = "tool\u2801" + "\u2800" * 60 + FORGED
    output = _suggest(tmp_path, monkeypatch, "n\n", name=name)
    assert "\u2800" not in output
    assert "tool\u2801" + "\\u2800" * 60 + FORGED in output.partition("[1/1]")[2]


def test_suggest_register_shows_warnings_literally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    analyze = suggest_register.SuggestionEngine.analyze

    def with_warning(self: Any, *args: Any, **kwargs: Any) -> Any:
        found = analyze(self, *args, **kwargs)
        found[0].warnings = [HOSTILE]
        return found

    monkeypatch.setattr(suggest_register.SuggestionEngine, "analyze", with_warning)
    questions = _suggest(tmp_path, monkeypatch, "n\n", name="plain").partition("[1/1]")[2]
    _assert_literal(questions)


def test_suggest_register_shows_a_draft_that_is_not_yaml_on_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def break_it(path: Path) -> None:
        path.write_text("name: [", encoding="utf-8")

    monkeypatch.setattr(suggest_register, "_open_editor", break_it)
    questions = _suggest(tmp_path, monkeypatch, "e\ny\n").partition("[1/1]")[2]
    _assert_literal(questions)
    error = next(line for line in questions.split("\n") if "Validation error:" in line)
    assert "YAML parse error in tool-a[conceal]" in error and "line 1, column 8" in error


def test_suggest_register_keeps_an_ordinary_name_as_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = _suggest(tmp_path, monkeypatch, "y\n", name="web search-v2")
    assert "[1/1] tool: web search-v2  (2 calls, confidence 80%)" in output


# --------------------------------------------------------------------------- the other questions


def _dependent(name: str, version: str, db_path: Path | None = None) -> list[str]:
    return [f"{HOSTILE}@1.0.0"]


def test_unregister_shows_the_typed_name_and_the_dependents_literally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import novafabric.cli.unregister as unregister

    db = ["--db", str(tmp_path / "reg.db")]
    alone = runner.invoke(app, ["unregister", f"{HOSTILE}@1.0", *db], input="n\n")
    assert alone.stdout.count("\n") == 2  # the question with its answer, and "Aborted."
    _assert_literal(alone.stdout)
    monkeypatch.setattr(unregister, "registered_dependents", _dependent)
    result = runner.invoke(app, ["unregister", "tool@1.0", *db], input="n\n")
    _assert_literal(result.stderr)
    assert "Permanently delete tool@1.0 from the registry? [y/N]: n" in result.stdout


@pytest.mark.parametrize("command", [
    ["promote", "direct", f"{HOSTILE}@1.0", "--to", "staging", "--force"],
    ["prompt", "promote", f"{HOSTILE}@1.0", "--to", "staging", "--force"],
])
def test_a_forced_promotion_asks_for_the_name_literally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: list[str]
) -> None:
    monkeypatch.setattr(service, "get_asset", lambda *a, **k: {"asset_type": "prompt"})
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(tmp_path / "reg.db"))
    result = runner.invoke(app, command, input="no\n")
    assert result.exit_code == 1
    assert "to confirm forced promotion" in result.output
    _assert_literal(result.output)


def test_jobs_cancel_shows_the_recorded_kind_literally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "jobs.db"
    monkeypatch.setenv("NOVAFABRIC_JOBS_DB", str(db))
    job_id = JobStore(db).enqueue(HOSTILE, {}).job_id
    result = runner.invoke(app, ["jobs", "cancel", job_id], input="n\n")
    assert f"Cancel queued job {job_id} (a[conceal]" in result.output
    _assert_literal(result.output)


def test_support_bundle_shows_log_names_and_the_path_literally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    logs = tmp_path / "logs"
    logs.mkdir()
    name = HOSTILE.replace("/", "-")
    (logs / f"{name}.log").write_text("ready\n", encoding="utf-8")
    monkeypatch.setenv("NOVAFABRIC_LOG_DIR", str(logs))
    result = runner.invoke(
        app, ["support-bundle", "--confirm", "-o", str(tmp_path / f"{name}.tar.gz")], input="n\n")
    listed, _, question = result.output.partition("Write these files to")
    for part in (listed, question):
        assert "[conceal]b[-conceal]\\x1b[2K\\rc\\n" + FORGED in part
        assert [ch for ch in RAW if ch in part] == []


#: Fields of a question that are a count or one of our own words.
_OWN_WORDS = {"due_count", "job.state.value"}


def test_every_question_of_the_cli_passes_its_values_through_question_text() -> None:
    questions, raw = 0, []
    for path in sorted(Path(suggest_register.__file__).parent.rglob("*.py")):
        for call in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(call, ast.Call) or not call.args:
                continue
            if ast.unparse(call.func) not in ("typer.confirm", "typer.prompt", "input"):
                continue
            questions += 1
            text = call.args[0]
            fields = [p.value for p in getattr(text, "values", [])
                      if isinstance(p, ast.FormattedValue)]
            if not isinstance(text, (ast.Constant, ast.JoinedStr)):
                fields = [text]
            raw += [f"{path.name}:{call.lineno}: {ast.unparse(f)}" for f in fields
                    if not ast.unparse(f).startswith("question_text(")
                    and ast.unparse(f) not in _OWN_WORDS]
    assert questions >= 9
    assert raw == []

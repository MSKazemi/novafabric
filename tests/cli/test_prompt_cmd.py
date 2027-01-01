"""CLI tests for `nova prompt` (ADR-0112 + ADR-0115, experimental).

Covers:
- `nova prompt --help` smoke (all seven subcommands present)
- register: inline template, text file, chat JSON file, idempotent re-register
- register failures: both/neither template source, bad --config, bad chat file,
  bad slug, variable-mismatch warning
- register (composition): includes-lines printed, unknown ref exit 1
- get: latest, pinned version, --json, frozen ref, not-found exit 1
- list: summaries, one prompt's versions, not-found exit 1
- history: table + --json
- diff: identical exit 0, changed exit 1, json format, bare ref rejected
- compose: manifest table, --json (schema-shaped), --assembled, label
  selector, not-found exit 1
- tree: indented DAG with [label] flag, not-found exit 1
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolated_registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nova-home"))
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(tmp_path / "registry.db"))


def _register(*extra: str) -> None:
    result = runner.invoke(
        app,
        ["prompt", "register", "triage", "--template", "You triage {ticket}.",
         "--var", "ticket", "-m", "first", *extra],
    )
    assert result.exit_code == 0, result.output


def test_prompt_help_lists_subcommands() -> None:
    result = runner.invoke(app, ["prompt", "--help"])
    assert result.exit_code == 0
    for sub in ("register", "get", "list", "history", "diff", "compose", "tree"):
        assert sub in result.output


def test_register_inline_template_creates_v1_with_ref() -> None:
    result = runner.invoke(
        app,
        ["prompt", "register", "triage", "-t", "You triage {ticket}.",
         "--var", "ticket", "-m", "first"],
    )
    assert result.exit_code == 0, result.output
    assert "triage@1" in result.output
    assert "prompt:triage@1+sha256:" in result.output


def test_register_from_text_file(tmp_path: Path) -> None:
    body = tmp_path / "prompt.txt"
    body.write_text("Answer only from {context}.", encoding="utf-8")
    result = runner.invoke(
        app, ["prompt", "register", "ctx", "--file", str(body), "--var", "context"]
    )
    assert result.exit_code == 0, result.output
    assert "ctx@1" in result.output


def test_register_chat_form_from_json_file(tmp_path: Path) -> None:
    messages = tmp_path / "messages.json"
    messages.write_text(
        json.dumps(
            [
                {"role": "system", "content": "You triage tickets."},
                {"role": "user", "content": "Ticket: {ticket_body}"},
            ]
        ),
        encoding="utf-8",
    )
    result = runner.invoke(
        app,
        ["prompt", "register", "chat", "--file", str(messages),
         "--var", "ticket_body", "--config", '{"temperature": 0.2}', "--json"],
    )
    assert result.exit_code == 0, result.output
    record = json.loads(result.output)
    assert record["version"] == 1
    assert record["template"][0]["role"] == "system"
    assert record["config"] == {"temperature": 0.2}


def test_register_identical_content_is_idempotent() -> None:
    _register()
    result = runner.invoke(
        app,
        ["prompt", "register", "triage", "-t", "You triage {ticket}.",
         "--var", "ticket", "-m", "same again"],
    )
    assert result.exit_code == 0
    assert "Unchanged content" in result.output
    assert "triage@1" in result.output


def test_register_changed_content_increments() -> None:
    _register()
    result = runner.invoke(
        app, ["prompt", "register", "triage", "-t", "Different body."]
    )
    assert result.exit_code == 0
    assert "triage@2" in result.output


def test_register_requires_exactly_one_template_source(tmp_path: Path) -> None:
    neither = runner.invoke(app, ["prompt", "register", "x"])
    assert neither.exit_code == 2
    f = tmp_path / "t.txt"
    f.write_text("body", encoding="utf-8")
    both = runner.invoke(
        app, ["prompt", "register", "x", "-t", "body", "--file", str(f)]
    )
    assert both.exit_code == 2


def test_register_rejects_bad_config_and_missing_file(tmp_path: Path) -> None:
    bad_cfg = runner.invoke(
        app, ["prompt", "register", "x", "-t", "b", "--config", "not-json"]
    )
    assert bad_cfg.exit_code == 2
    non_object = runner.invoke(
        app, ["prompt", "register", "x", "-t", "b", "--config", "[1]"]
    )
    assert non_object.exit_code == 2
    missing = runner.invoke(
        app, ["prompt", "register", "x", "--file", str(tmp_path / "nope.txt")]
    )
    assert missing.exit_code == 2


@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity"])
def test_register_refuses_a_non_finite_config_number(token: str) -> None:
    # json.loads accepts these tokens; the hash covered "NaN" while the stored
    # record held null, so the content hash did not match its own record.
    result = runner.invoke(
        app,
        ["prompt", "register", "x", "-t", "b", "--config", f'{{"temperature": {token}}}'],
    )
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert "NaN or infinite" in " ".join(result.output.split())
    listed = runner.invoke(app, ["prompt", "list", "x"])
    assert listed.exit_code == 1, listed.output  # nothing was registered


def test_register_rejects_bad_chat_json(tmp_path: Path) -> None:
    not_json = tmp_path / "bad.json"
    not_json.write_text("{oops", encoding="utf-8")
    assert (
        runner.invoke(app, ["prompt", "register", "x", "-f", str(not_json)]).exit_code
        == 2
    )
    obj = tmp_path / "obj.json"
    obj.write_text('{"role": "user"}', encoding="utf-8")
    assert (
        runner.invoke(app, ["prompt", "register", "x", "-f", str(obj)]).exit_code == 2
    )
    bad_role = tmp_path / "role.json"
    bad_role.write_text('[{"role": "narrator", "content": "x"}]', encoding="utf-8")
    assert (
        runner.invoke(app, ["prompt", "register", "x", "-f", str(bad_role)]).exit_code
        == 1
    )


def test_register_rejects_non_slug_prompt_id() -> None:
    result = runner.invoke(app, ["prompt", "register", "Not-Valid", "-t", "b"])
    assert result.exit_code == 1


def test_register_warns_on_variable_mismatch() -> None:
    result = runner.invoke(
        app, ["prompt", "register", "warned", "-t", "uses {other}", "--var", "unused"]
    )
    assert result.exit_code == 0
    assert "warning" in result.output


def test_get_latest_and_pinned_version() -> None:
    _register()
    runner.invoke(app, ["prompt", "register", "triage", "-t", "v2 body"])
    latest = runner.invoke(app, ["prompt", "get", "triage"])
    assert latest.exit_code == 0
    assert "triage@2" in latest.output
    pinned = runner.invoke(app, ["prompt", "get", "triage@1", "--json"])
    assert pinned.exit_code == 0
    record = json.loads(pinned.output)
    assert record["version"] == 1
    assert record["template"] == "You triage {ticket}."


def test_get_missing_prompt_exits_1() -> None:
    assert runner.invoke(app, ["prompt", "get", "ghost"]).exit_code == 1
    _register()
    assert runner.invoke(app, ["prompt", "get", "triage@99"]).exit_code == 1
    assert runner.invoke(app, ["prompt", "get", "triage@nope"]).exit_code == 2


def test_list_all_and_single_prompt() -> None:
    empty = runner.invoke(app, ["prompt", "list"])
    assert empty.exit_code == 0
    assert "No managed prompts" in empty.output

    _register()
    runner.invoke(app, ["prompt", "register", "triage", "-t", "v2"])
    all_prompts = runner.invoke(app, ["prompt", "list"])
    assert all_prompts.exit_code == 0
    assert "triage" in all_prompts.output

    versions = runner.invoke(app, ["prompt", "list", "triage"])
    assert versions.exit_code == 0
    assert "Versions of 'triage'" in versions.output

    missing = runner.invoke(app, ["prompt", "list", "ghost"])
    assert missing.exit_code == 1


def test_history_shows_commit_messages() -> None:
    _register()
    runner.invoke(app, ["prompt", "register", "triage", "-t", "v2", "-m", "tighten"])
    result = runner.invoke(app, ["prompt", "history", "triage"])
    assert result.exit_code == 0
    assert "first" in result.output
    assert "tighten" in result.output

    as_json = runner.invoke(app, ["prompt", "history", "triage", "--json"])
    records = json.loads(as_json.output)
    assert [r["version"] for r in records] == [1, 2]

    assert runner.invoke(app, ["prompt", "history", "ghost"]).exit_code == 1


def test_diff_identical_versions_exit_0() -> None:
    _register()
    result = runner.invoke(app, ["prompt", "diff", "triage@1", "triage@1"])
    assert result.exit_code == 0
    assert "No differences" in result.output


def test_diff_changed_versions_exit_1_unified_and_json() -> None:
    _register()
    runner.invoke(
        app,
        ["prompt", "register", "triage", "-t", "New body {ticket}.",
         "--var", "ticket", "--config", '{"temperature": 0.5}'],
    )
    unified = runner.invoke(app, ["prompt", "diff", "triage@1", "triage@2"])
    assert unified.exit_code == 1
    assert "New body" in unified.output
    # Both sides of the diff are its output: a removed line is red, not an error.
    changed = [line for line in unified.stdout.splitlines() if line.startswith(("-", "+"))]
    assert any(line.startswith("-") and not line.startswith("---") for line in changed)
    assert unified.stderr == ""

    structured = runner.invoke(
        app, ["prompt", "diff", "triage@1", "triage@2", "--output-format", "json"]
    )
    assert structured.exit_code == 1
    payload = json.loads(structured.output)
    assert payload["identical"] is False
    assert payload["changed"]["template"]["to"] == "New body {ticket}."
    assert payload["added"]["config.temperature"] == 0.5


def test_diff_requires_pinned_versions_and_existing_refs() -> None:
    _register()
    bare = runner.invoke(app, ["prompt", "diff", "triage", "triage@1"])
    assert bare.exit_code == 2
    missing = runner.invoke(app, ["prompt", "diff", "triage@1", "triage@9"])
    assert missing.exit_code == 1


def _register_composed() -> None:
    """footer@1, pre@1 (+label production), root@1 including both."""
    for args in (
        ["prompt", "register", "footer", "-t", "Never guess."],
        ["prompt", "register", "pre", "-t", "You are careful."],
        ["label", "set", "prompt:pre", "production", "1"],
        [
            "prompt", "register", "root",
            "-t", "{{@prompt:pre@production}}\nDo it.\n{{@prompt:footer@1}}",
        ],
    ):
        result = runner.invoke(app, args)
        assert result.exit_code == 0, result.output


def test_register_composed_prints_includes_lines() -> None:
    _register_composed()
    result = runner.invoke(
        app, ["prompt", "register", "root2", "-t", "x {{@prompt:footer@1}}"]
    )
    assert result.exit_code == 0, result.output
    assert "includes: @prompt:footer@1" in result.output


def test_register_unknown_composition_ref_exits_1() -> None:
    result = runner.invoke(
        app, ["prompt", "register", "root", "-t", "x {{@prompt:ghost@1}}"]
    )
    assert result.exit_code == 1
    assert "does not resolve" in result.output


def test_compose_table_output_and_selectors() -> None:
    _register_composed()
    result = runner.invoke(app, ["prompt", "compose", "root"])
    assert result.exit_code == 0, result.output
    assert "Composition of root@1" in result.output
    assert "assembled_prompt_hash" in result.output  # rich may wrap the value
    assert "max_depth: 1" in result.output

    pinned = runner.invoke(app, ["prompt", "compose", "root@1"])
    assert pinned.exit_code == 0

    via_label = runner.invoke(app, ["prompt", "compose", "pre@production"])
    assert via_label.exit_code == 0, via_label.output
    assert "Composition of pre@1" in via_label.output


def test_compose_json_is_manifest_shaped() -> None:
    _register_composed()
    result = runner.invoke(app, ["prompt", "compose", "root", "--json"])
    assert result.exit_code == 0, result.output
    manifest = json.loads(result.output)
    assert manifest["schema_version"] == "0.1.0"
    assert manifest["root"]["name"] == "root"
    assert {n["name"] for n in manifest["included"]} == {"root", "pre", "footer"}
    assert len(manifest["edges"]) == 2
    kinds = {e["ref"]: e["selector_kind"] for e in manifest["edges"]}
    assert kinds["@prompt:pre@production"] == "label"
    assert kinds["@prompt:footer@1"] == "version"


def test_compose_assembled_prints_spliced_template() -> None:
    _register_composed()
    result = runner.invoke(app, ["prompt", "compose", "root", "--assembled"])
    assert result.exit_code == 0, result.output
    assert result.output.strip() == "You are careful.\nDo it.\nNever guess."


def test_compose_missing_prompt_exits_1() -> None:
    assert runner.invoke(app, ["prompt", "compose", "ghost"]).exit_code == 1
    _register_composed()
    assert runner.invoke(app, ["prompt", "compose", "root@nolabel"]).exit_code == 1


def test_tree_shows_children_and_label_flag() -> None:
    _register_composed()
    result = runner.invoke(app, ["prompt", "tree", "root"])
    assert result.exit_code == 0, result.output
    assert "root@1" in result.output
    assert "pre" in result.output
    assert "footer" in result.output
    assert "@production → v1" in result.output
    assert "[label]" in result.output
    assert "@1 → v1" in result.output


def test_tree_missing_prompt_exits_1() -> None:
    assert runner.invoke(app, ["prompt", "tree", "ghost"]).exit_code == 1


# ---------------------------------------------------------------------------
# promote — thin alias into the eval-gated path (ADR-0112 P4)
# ---------------------------------------------------------------------------


def test_promote_help_describes_it_as_an_alias() -> None:
    result = runner.invoke(app, ["prompt", "promote", "--help"])
    assert result.exit_code == 0
    assert "alias" in result.output.lower()


def test_promote_requires_an_at_version_ref() -> None:
    result = runner.invoke(app, ["prompt", "promote", "triage", "--to", "staging"])
    assert result.exit_code == 2
    assert "prompt_id@version" in result.output


def test_promote_unknown_prompt_exits_1() -> None:
    result = runner.invoke(
        app, ["prompt", "promote", "nope@1.0.0", "--to", "staging"]
    )
    assert result.exit_code == 1


def test_promote_refuses_a_non_prompt_asset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The command is named for prompts; it must not become a back door.

    A general promotion path already exists (`nova promote direct`). This
    surface exists to promote prompts, and silently accepting another asset
    type would make its name a lie. Stubbed at the lookup rather than by
    registering a real agent, so the guard is always exercised instead of
    skipped when another asset type's registration shape changes.
    """
    monkeypatch.setattr(
        "novafabric.registry.service.get_asset",
        lambda name, version: {"asset_type": "agent", "name": name},
    )
    promoted: list[object] = []
    monkeypatch.setattr(
        "novafabric.registry.service.promote_asset",
        lambda *a, **k: promoted.append(a) or {"status": "staging"},
    )

    result = runner.invoke(
        app, ["prompt", "promote", "some-agent@1.0.0", "--to", "staging"]
    )
    assert result.exit_code == 2
    assert "not 'prompt'" in result.output
    assert promoted == [], "a non-prompt asset must never reach promote_asset"


def test_promote_delegates_for_a_real_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    """The happy path must reach the shared eval-gated promotion service."""
    monkeypatch.setattr(
        "novafabric.registry.service.get_asset",
        lambda name, version: {"asset_type": "prompt", "name": name},
    )
    calls: list[tuple] = []

    def _promote(name, version, to, **kwargs):
        calls.append((name, version, str(to)))
        return {"status": "staging", "forced_promotion": False}

    monkeypatch.setattr("novafabric.registry.service.promote_asset", _promote)

    result = runner.invoke(
        app, ["prompt", "promote", "triage@1.2.0", "--to", "staging"]
    )
    assert result.exit_code == 0, result.output
    assert calls and calls[0][0] == "triage" and calls[0][1] == "1.2.0"
    assert "Promoted" in result.output


# ── review cli-b-07: prompt text is shown verbatim, never as Rich markup ──────


def _register_text(template: str, message: str = "first") -> None:
    result = runner.invoke(
        app, ["prompt", "register", "brk", "--template", template, "--var", "q", "-m", message]
    )
    assert result.exit_code == 0, result.output


def test_get_shows_bracketed_template_text_verbatim() -> None:
    """`Use [tool_a] to answer {q}` printed as `Use  to answer {q}`."""
    _register_text("Use [tool_a] to answer {q}", message="adds [beta] flag")
    result = runner.invoke(app, ["prompt", "get", "brk@1"])
    assert result.exit_code == 0, result.output
    assert "[tool_a]" in result.output
    assert "[beta]" in result.output


def test_a_closing_tag_in_a_template_does_not_crash_get() -> None:
    """`Reply then [/end]` raised MarkupError (traceback, exit 1)."""
    _register_text("Reply {q} then [/end]")
    result = runner.invoke(app, ["prompt", "get", "brk"])
    assert result.exit_code == 0, result.output
    assert isinstance(result.exception, (type(None), SystemExit))
    assert "[/end]" in result.output


def test_diff_shows_the_bracketed_change() -> None:
    """Both sides rendered as `Use  to answer {q}`: the reviewer saw no change."""
    _register_text("Use [tool_a] to answer {q}")
    _register_text("Use [tool_b] to answer {q}", message="second")
    result = runner.invoke(app, ["prompt", "diff", "brk@1", "brk@2"])
    assert result.exit_code == 1, result.output
    assert "[tool_a]" in result.output and "[tool_b]" in result.output


def test_history_shows_a_bracketed_commit_message() -> None:
    _register_text("Use [x] {q}", message="fix [/bold] typo")
    result = runner.invoke(app, ["prompt", "history", "brk"])
    assert result.exit_code == 0, result.output
    assert "[/bold]" in result.output


# ---------------------------------------------------------------------------
# Invisible characters: a warning at `register`, escapes at `get` on a terminal
# ---------------------------------------------------------------------------

_HIDDEN = "Read it.\nCha\u200bnge \u202enothing\u202c." + chr(0xE0055)


def test_register_warns_about_hidden_characters_on_stderr(tmp_path: Path) -> None:
    skill = tmp_path / "SKILL.md"
    skill.write_text(_HIDDEN, encoding="utf-8")
    result = runner.invoke(app, ["prompt", "register", "inspect", "-f", str(skill), "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["template"] == _HIDDEN  # stored as it is
    assert result.stderr == (
        "warning: the text holds 4 invisible or direction-changing characters "
        "(U+200B, U+202C, U+202E, U+E0055), first on line 2; "
        "a model reads them, a person does not see them\n"
    )


def test_register_names_the_message_and_caps_the_code_points(tmp_path: Path) -> None:
    chat = tmp_path / "chat.json"
    tags = "".join(chr(0xE0061 + i) for i in range(20))
    chat.write_text(
        json.dumps([{"role": "system", "content": "ok"}, {"role": "user", "content": "x" + tags}])
    )
    result = runner.invoke(app, ["prompt", "register", "chat", "-f", str(chat)])

    assert result.exit_code == 0, result.output
    assert "U+E0068 and 12 more), first on line 1 of message 2" in result.stderr
    assert result.stderr.count("\n") == 1
    assert "registered" in result.stdout.lower()


@pytest.mark.parametrize(
    "text",
    [
        "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645",  # Persian
        "\u0645\u0631\u062d\u0628\u0627 \u200eNova\u200e",  # Arabic
        "\u0915\u094d\u200d\u0937",  # Hindi
        "\U0001f469\u200d\U0001f4bb",  # emoji
    ],
)
def test_register_does_not_warn_about_ordinary_writing(text: str) -> None:
    result = runner.invoke(app, ["prompt", "register", "plain", "-t", text])
    assert result.exit_code == 0, result.output
    assert result.stderr == ""


@pytest.mark.parametrize("terminal", [True, False])
def test_get_spells_hidden_characters_only_on_a_terminal(
    terminal: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = "Cha\u200bnge \u0645\u06cc\u200c\u0634\u0648\u062f"
    assert runner.invoke(app, ["prompt", "register", "p", "-t", text]).exit_code == 0
    monkeypatch.setattr("novafabric.cli.prompt._stdout_is_terminal", lambda: terminal)

    panel = runner.invoke(app, ["prompt", "get", "p"]).stdout
    raw = runner.invoke(app, ["prompt", "get", "p", "--json"]).stdout

    assert json.loads(raw)["template"] == text
    for output in (panel, raw):
        assert ("Cha\\u200bnge" in output) is terminal
        assert ("\u200b" in output) is not terminal
        assert "\u200c" in output  # Persian spelling stays readable

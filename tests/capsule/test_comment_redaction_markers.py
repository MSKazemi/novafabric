"""A comment that is nothing but redacted secrets is refused, as documented.

``gate_comment_body(redact=True)`` refused a body only when the redacted text was
empty. Masking replaces each secret with ``[REDACTED:<rule>]``, so that never
happened: a body made only of secrets was stored as a line of markers, although the
docstring and ``docs/cli-reference.md`` say a body emptied by redaction is refused.
The markers are now ignored when deciding whether anything is left.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.capsule.comments import CommentSecretError, gate_comment_body

_SECRET = "sk-ant-" + "a" * 40
_SECRET_2 = "sk-ant-" + "b" * 40


@pytest.mark.parametrize(
    "body",
    [
        _SECRET,
        f"  {_SECRET}  ",
        f"{_SECRET}\n{_SECRET_2}",
        f"{_SECRET} {_SECRET_2}",
    ],
)
def test_an_all_secret_body_is_refused(body: str) -> None:
    with pytest.raises(CommentSecretError, match="empty after secret redaction") as err:
        gate_comment_body(body, redact=True)
    assert _SECRET not in str(err.value)


def test_a_body_with_words_beside_the_secret_is_kept() -> None:
    body, redacted = gate_comment_body(f"rotated {_SECRET} today", redact=True)
    assert redacted is True
    assert body.startswith("rotated ")
    assert body.endswith(" today")
    assert "[REDACTED:" in body
    assert _SECRET not in body


def test_a_literal_marker_beside_a_secret_is_not_content() -> None:
    # A user who types a marker-shaped string next to a real secret has still
    # written nothing but placeholders.
    with pytest.raises(CommentSecretError):
        gate_comment_body(f"[REDACTED:typed] {_SECRET}", redact=True)


def test_a_clean_marker_shaped_body_is_untouched() -> None:
    # No secret matched: the gate never redacts, so the marker check never runs.
    assert gate_comment_body("[REDACTED:example]", redact=True) == (
        "[REDACTED:example]",
        False,
    )


def test_without_redact_the_secret_is_still_refused_by_rule() -> None:
    with pytest.raises(CommentSecretError, match="secret pattern"):
        gate_comment_body(_SECRET)


def test_cli_add_refuses_an_all_secret_body_with_redact(tmp_path: Path) -> None:
    from novafabric.cli.main import app

    capsule = tmp_path / "capsule"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: 01HXAY7M5JZ8R7K4P9DPBYK2WX\n", encoding="utf-8")

    result = CliRunner().invoke(
        app,
        ["comment", "add", "--subject", str(capsule), "--body", _SECRET, "--redact",
         "--author", "tester"],
    )

    assert isinstance(result.exception, SystemExit), result.output
    assert result.exit_code == 3, result.output
    assert "empty after secret redaction" in result.output
    assert _SECRET not in result.output
    assert not (capsule / "comments.jsonl").exists()

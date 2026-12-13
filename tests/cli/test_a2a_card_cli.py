"""nova a2a-card — CLI surface for ADR-0149 D1 / NF-171."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

CARD = {
    "name": "planner",
    "provider": {"organization": "acme"},
    "url": "https://acme.example/a2a",
    "skills": [{"id": "plan", "name": "Plan tasks"}],
    "capabilities": {"streaming": True},
    "securitySchemes": {"oauth2": {"type": "oauth2"}},
    "signature": {"alg": "EdDSA", "sig": "deadbeef"},
}


@pytest.fixture()
def card_file(tmp_path: Path) -> Path:
    p = tmp_path / "card.json"
    p.write_text(json.dumps(CARD))
    return p


def test_capture_writes_a_facet_with_the_full_card(
    card_file: Path, tmp_path: Path
) -> None:
    out = tmp_path / "facet.json"
    result = runner.invoke(app, [
        "a2a-card", "capture", "--card", str(card_file), "--out", str(out),
        "--well-known-url", "https://acme.example/.well-known/agent.json",
    ])

    assert result.exit_code == 0, result.output
    facet = json.loads(out.read_text())
    assert facet["card"] == CARD
    assert facet["card_fingerprint"].startswith("sha256:")
    assert facet["signed"] is True


def test_capture_does_not_claim_the_signature_is_valid(
    card_file: Path, tmp_path: Path
) -> None:
    """The card has a signature block; nothing verified it."""
    out = tmp_path / "facet.json"
    runner.invoke(app, ["a2a-card", "capture", "--card", str(card_file),
                        "--out", str(out)])

    facet = json.loads(out.read_text())
    assert "signature_ok" not in facet, "an unchecked signature must not be reported"
    assert "unverified" in facet["signature_status"]


def test_capture_writes_the_portable_export(card_file: Path, tmp_path: Path) -> None:
    outputs = tmp_path / "outputs"
    result = runner.invoke(app, [
        "a2a-card", "capture", "--card", str(card_file),
        "--outputs", str(outputs), "--out", str(tmp_path / "facet.json"),
    ])

    assert result.exit_code == 0, result.output
    exported = list(outputs.glob("a2a-card-*.json"))
    assert len(exported) == 1
    assert json.loads(exported[0].read_text()) == CARD


def test_verify_passes_on_an_untouched_facet(card_file: Path, tmp_path: Path) -> None:
    facet = tmp_path / "facet.json"
    runner.invoke(app, ["a2a-card", "capture", "--card", str(card_file),
                        "--out", str(facet)])

    result = runner.invoke(app, ["a2a-card", "verify", "--facet", str(facet)])
    assert result.exit_code == 0, result.output


def test_verify_exits_one_when_the_card_was_altered(
    card_file: Path, tmp_path: Path
) -> None:
    facet_path = tmp_path / "facet.json"
    runner.invoke(app, ["a2a-card", "capture", "--card", str(card_file),
                        "--out", str(facet_path)])

    doc = json.loads(facet_path.read_text())
    doc["card"]["name"] = "impostor"
    facet_path.write_text(json.dumps(doc))

    result = runner.invoke(app, ["a2a-card", "verify", "--facet", str(facet_path)])
    assert result.exit_code == 1, result.output


def test_a_missing_card_exits_two(tmp_path: Path) -> None:
    result = runner.invoke(app, ["a2a-card", "capture", "--card",
                                 str(tmp_path / "nope.json")])
    assert result.exit_code == 2


@pytest.mark.parametrize(
    "content",
    [
        b'{"name": "\xff"}',
        b'{"name": ' + b"1" * 5000 + b"}",
        b"[" * 200_000 + b"]" * 200_000,
        # Parses, but is too deep to be written back indented.
        b'{"name": "a", "x": ' + b"[" * 2000 + b"]" * 2000 + b"}",
    ],
    ids=["not-utf8", "huge-int", "deep-nesting", "too-deep-to-write"],
)
@pytest.mark.parametrize("command", [("capture", "--card"), ("verify", "--facet")])
def test_an_unreadable_input_file_exits_two(
    tmp_path: Path, command: tuple[str, str], content: bytes
) -> None:
    doc = tmp_path / "input.json"
    doc.write_bytes(content)
    result = runner.invoke(app, ["a2a-card", command[0], command[1], str(doc)])
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "could not read" in result.output.lower()


@pytest.mark.parametrize(("levels", "code"), [(512, 0), (513, 2)])
def test_capture_applies_the_same_nesting_limit_on_every_python(
    tmp_path: Path, levels: int, code: int
) -> None:
    # The card object is one level itself; the list adds the rest.
    nested = "[" * (levels - 1) + "]" * (levels - 1)
    doc = tmp_path / "card.json"
    doc.write_text('{"name": "a", "x": ' + nested + "}")
    out = tmp_path / "facet.json"
    result = runner.invoke(app, ["a2a-card", "capture", "--card", str(doc), "--out", str(out)])
    assert result.exit_code == code, result.output
    assert out.exists() is (code == 0)


def _card_of(levels: int) -> dict[str, object]:
    """A card nested *levels* deep, counting the card object itself."""
    value: list[object] = []
    for _ in range(levels - 2):
        value = [value]
    return {"name": "a", "x": value}


@pytest.mark.parametrize("wrap", ["facet", "capsule"])
def test_verify_accepts_every_card_that_capture_accepts(tmp_path: Path, wrap: str) -> None:
    card = tmp_path / "card.json"
    card.write_text(json.dumps(_card_of(512)))
    out = tmp_path / "facet.json"
    captured = runner.invoke(
        app, ["a2a-card", "capture", "--card", str(card), "--out", str(out)]
    )
    assert captured.exit_code == 0, captured.output
    if wrap == "capsule":
        out.write_text(json.dumps({"facets": {"a2a_card": json.loads(out.read_text())}}))
    result = runner.invoke(app, ["a2a-card", "verify", "--facet", str(out)])
    assert result.exit_code == 0, result.output


@pytest.mark.parametrize("wrap", ["facet", "capsule"])
def test_verify_refuses_a_card_past_the_limit(tmp_path: Path, wrap: str) -> None:
    card = tmp_path / "card.json"
    card.write_text(json.dumps(_card_of(2)))
    out = tmp_path / "captured.json"
    captured = runner.invoke(
        app, ["a2a-card", "capture", "--card", str(card), "--out", str(out)]
    )
    assert captured.exit_code == 0, captured.output
    facet = {**json.loads(out.read_text()), "card": _card_of(513)}
    doc = {"facets": {"a2a_card": facet}} if wrap == "capsule" else facet
    path = tmp_path / "facet.json"
    path.write_text(json.dumps(doc))
    result = runner.invoke(app, ["a2a-card", "verify", "--facet", str(path)])
    assert result.exit_code == 2, result.output
    assert "nested" in result.output


def test_a_card_with_an_unencodable_string_exits_two(tmp_path: Path) -> None:
    p = tmp_path / "card.json"
    p.write_text('{"name": "\\ud800"}')
    result = runner.invoke(app, ["a2a-card", "capture", "--card", str(p)])
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), result.exception


def test_verify_prints_markup_like_input_literally(tmp_path: Path) -> None:
    p = tmp_path / "facet.json"
    p.write_text(json.dumps({"card": "[/x]"}))
    result = runner.invoke(app, ["a2a-card", "verify", "--facet", str(p)])
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "[/x]" in result.output


def test_a_non_object_card_exits_two(tmp_path: Path) -> None:
    p = tmp_path / "card.json"
    p.write_text("[1,2,3]")
    result = runner.invoke(app, ["a2a-card", "capture", "--card", str(p)])
    assert result.exit_code == 2

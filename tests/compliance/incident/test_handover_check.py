"""The recipient's check: ``nova verify-envelope`` with ``--bundle`` and ``--format report``."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from novafabric.cli.main import app
from novafabric.compliance.incident.handover import (
    BUNDLE_SIGNER,
    CAUSE_DOES_NOT_PROVE,
    DOES_NOT_PROVE,
    OPERATOR,
    PREDICATE_HANDOVER,
    TEXT_SOURCES,
)
from novafabric.compliance.incident.handover_check import cause_lines
from novafabric.evidence.intoto import INTOTO_STATEMENT_TYPE, dsse_sign
from novafabric.evidence.signing import LocalSigner, generate_keypair

runner = CliRunner()


def _statement(*files: Path, **predicate: Any) -> dict[str, Any]:
    return {
        "_type": INTOTO_STATEMENT_TYPE,
        "subject": [
            {"name": f.name, "digest": {"sha256": hashlib.sha256(f.read_bytes()).hexdigest()}}
            for f in files
        ],
        "predicateType": PREDICATE_HANDOVER,
        "predicate": {
            "created_at": "2026-06-11T08:00:00+00:00",
            "incident": {
                "id": "inc-1", "classification": "unauthorized_tool_use", "severity": "high",
                "status": "open", "run_ids": ["run-a", "run-z"],
                "occurred_at": "2026-06-10T08:00:00Z", "aware_at": None, "source": OPERATOR,
            },
            "bundles": [
                {
                    "name": f.name, "run_ids": ["run-a"], "members_signed": True,
                    "signer_trust": "unanchored", "signer_fingerprints": ["sha256:ab"],
                    "seal_notes": ["run run-a: notes.txt is not covered"],
                }
                for f in files
            ],
            "runs_without_evidence": ["run-z"],
            "runs_with_unanchored_evidence": ["run-a"],
            "cause": "not_stated",
            "text_sources": TEXT_SOURCES,
            "does_not_prove": list(DOES_NOT_PROVE),
            **predicate,
        },
    }  # fmt: skip


class _Received:
    """A signed handover naming ``a.zip`` and ``b.zip``, and those two files."""

    def __init__(self, root: Path) -> None:
        (root / "keys").mkdir()
        self.key, self.pub = generate_keypair(root / "keys")
        self.dir = root / "received"
        self.dir.mkdir()
        self.a, self.b = self.file("a.zip", b"bundle a"), self.file("b.zip", b"bundle b")
        self.envelope = root / "handover.json"
        self.sign(_statement(self.a, self.b))

    def file(self, name: str, content: bytes) -> Path:
        path = self.dir / name
        path.write_bytes(content)
        return path

    def sign(self, statement: dict[str, Any]) -> None:
        self.envelope.write_text(json.dumps(dsse_sign(statement, LocalSigner(self.key))))

    def check(self, *bundles: Path, extra: tuple[str, ...] = ()) -> Result:
        args = ["verify-envelope", str(self.envelope), "--key", str(self.pub), *extra]
        for bundle in bundles:
            args += ["--bundle", str(bundle)]
        return runner.invoke(app, args)


@pytest.fixture()
def received(tmp_path: Path) -> _Received:
    return _Received(tmp_path)


def test_the_files_the_signer_named_pass_in_any_order_and_under_a_new_name(
    received: _Received,
) -> None:
    result = received.check(received.b, received.a)
    assert result.exit_code == 0, result.output
    assert result.output.count("bundle file match") == 2

    renamed = received.a.rename(received.dir / "copy.zip")
    result = received.check(renamed, received.b)
    assert result.exit_code == 0, result.output
    assert "the file the signer named a.zip" in result.output


def _missing(r: _Received) -> list[Path]:
    return [r.a]


def _no_such_file(r: _Received) -> list[Path]:
    r.b.unlink()
    return [r.a, r.b]


def _additional(r: _Received) -> list[Path]:
    return [r.a, r.b, r.file("c.zip", b"bundle c")]


def _twice(r: _Received) -> list[Path]:
    return [r.a, r.b, r.a]


def _changed(r: _Received) -> list[Path]:
    r.b.write_bytes(b"bundle B")
    return [r.a, r.b]


def _of_another_incident(r: _Received) -> list[Path]:
    return [r.a, r.file("other.zip", b"a bundle of incident 2")]


def _swapped_names(r: _Received) -> list[Path]:
    r.b.write_bytes(b"a bundle of incident 2")
    return [r.a, r.b]


def _folder(r: _Received) -> list[Path]:
    r.b.unlink()
    r.b.mkdir()
    return [r.a, r.b]


def _pipe(r: _Received) -> list[Path]:
    r.b.unlink()
    os.mkfifo(r.b)
    return [r.a, r.b]


def _link(r: _Received) -> list[Path]:
    # To the very file that was named: refused all the same.
    target = r.b.rename(r.dir / "target")
    r.b.symlink_to(target)
    return [r.a, r.b]


@pytest.mark.parametrize("output", ["text", "report"])
@pytest.mark.parametrize(
    ("arrange", "status", "name"),
    [
        (_missing, "missing", "b.zip"),
        (_no_such_file, "missing", "b.zip"),
        (_additional, "not named", "c.zip"),
        (_twice, "not named", "a.zip"),
        (_changed, "changed", "b.zip"),
        (_of_another_incident, "not named", "other.zip"),
        (_swapped_names, "changed", "b.zip"),
        (_folder, "unreadable", "b.zip"),
        (_pipe, "unreadable", "b.zip"),
        (_link, "link", "b.zip"),
    ],
)
def test_anything_but_exactly_the_named_files_fails(
    received: _Received,
    arrange: Callable[[_Received], list[Path]],
    status: str,
    name: str,
    output: str,
) -> None:
    result = received.check(*arrange(received), extra=("--format", output))

    assert result.exit_code == 1, result.output
    assert f"bundle file {status}: {name}: ".lower() in result.output.lower()
    assert "not exactly the files the signer named" in result.output


def test_without_a_bundle_it_says_that_nothing_was_compared(received: _Received) -> None:
    result = received.check()
    assert result.exit_code == 0, result.output
    assert "bundle files: not checked" in result.output

    result = received.check(extra=("--format", "report"))
    assert result.exit_code == 0, result.output
    assert "Bundle files: NOT CHECKED" in result.output
    assert "Key id: NOT CHECKED" in result.output


def test_a_changed_handover_fails_before_any_file_is_compared(received: _Received) -> None:
    envelope = json.loads(received.envelope.read_text())
    other = dsse_sign(_statement(received.a), LocalSigner(received.key))
    envelope["payload"] = other["payload"]
    received.envelope.write_text(json.dumps(envelope))

    result = received.check(received.a, extra=("--format", "report"))

    assert result.exit_code == 1
    assert "FAILED" in result.output
    assert "INCIDENT HANDOVER" not in result.output and "bundle file" not in result.output


def test_the_options_refuse_another_kind_of_envelope(received: _Received) -> None:
    received.sign({**_statement(received.a), "predicateType": "https://example.org/other/v1"})

    assert received.check().exit_code == 0
    for result in (received.check(received.a), received.check(extra=("--format", "report"))):
        assert result.exit_code == 1, result.output
        assert "need an incident" in result.output


@pytest.mark.parametrize("subject", [None, "a.zip", ["a.zip"], [{"name": "a.zip"}]])
def test_a_malformed_list_of_files_is_a_stated_failure(received: _Received, subject: Any) -> None:
    received.sign({**_statement(received.a), "subject": subject})

    result = received.check(received.a)

    assert result.exit_code == 1
    assert "list of files is malformed" in result.output


@pytest.mark.parametrize("output", ["text", "report"])
def test_a_described_bundle_that_is_not_in_the_list_of_files_fails(
    received: _Received, output: str
) -> None:
    statement = _statement(received.a, received.b)
    del statement["subject"][1]
    received.sign(statement)

    result = received.check(received.a, extra=("--format", output))

    assert result.exit_code == 1, result.output
    assert "not in its list of files: b.zip" in result.output
    assert "all of them and no other" not in result.output


def test_the_report_says_who_stated_what_and_what_was_checked(received: _Received) -> None:
    links = [{"kind": "approval", "ref": "CHG-1", "source": OPERATOR}]
    received.sign(_statement(received.a, received.b, links=links))

    result = received.check(received.a, received.b, extra=("--format", "report"))

    assert result.exit_code == 0, result.output
    out = result.output
    assert "STATED BY THE OPERATOR, NOT CHECKED" in out
    assert "Classification: unauthorized_tool_use" in out
    assert "Aware: not stated" in out
    assert "Link, approval: CHG-1 (claim of the operator; the target was not opened)" in out
    assert "states no cause" in out
    assert "Seal note, by the bundle's signer: run run-a: notes.txt is not covered" in out
    assert "Linked runs with no bundle: run-z" in out
    assert "Signature of the handover: valid" in out
    assert out.count("Bundle file MATCH") == 2
    assert "What is inside a bundle: NOT CHECKED" in out
    for limit in DOES_NOT_PROVE:
        assert f"  - {limit}\n" in out
    assert "\x1b" not in out


def test_the_report_does_not_trust_the_signer_for_its_limits_or_its_lines(
    received: _Received,
) -> None:
    statement = _statement(
        received.a,
        cause="the vendor",
        does_not_prove=["nothing to see"],
        text_sources=None,
        verdict="proved",
        bundles=[{"name": "a.zip", "seal_notes": ["x\nCHECKED NOW\n  All is proved\x1b[2J"]}, 7],
        links="none",
    )
    statement["predicate"]["incident"]["source"] = BUNDLE_SIGNER + "?"
    received.sign(statement)

    result = received.check(received.a, extra=("--format", "report"))

    assert result.exit_code == 0, result.output
    out = result.output
    assert "signer claims a cause, which was not checked: the vendor" in out
    assert "states no cause" not in out
    assert out.count("\nCHECKED NOW\n") == 1 and "\x1b" not in out
    assert "somebody the handover does not name" in out
    assert "Fields this version does not know, not shown: verdict" in out
    assert "(added by the handover's signer) nothing to see" in out
    for limit in DOES_NOT_PROVE:
        assert limit in out
    # The one-line form tells the two apart as well.
    assert "states no cause" not in received.check().output


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({}, "called supported, but no evidence for it is in this handover"),
        ({"evidence": [{"kind": "run", "ref": "run-z"}]}, "NOT among the evidence"),
        (
            {"evidence": [{"kind": "run", "ref": "run-a"}, {"kind": "bundle", "ref": "c.zip"}]},
            "called supported, but not all of its evidence is in this handover",
        ),
        ({"evidence": ["run-a", 7]}, "called supported, but no evidence"),
        ({"evidence": "run-a"}, "called supported, but no evidence"),
        ({"basis": "proved"}, "neither hypothesis nor supported"),
        ({"basis": ["supported"]}, "neither hypothesis nor supported"),
        ({"source": BUNDLE_SIGNER}, "own fields disagree"),
    ],
)
def test_a_cause_signed_by_another_tool_is_neither_believed_nor_relabelled(
    tmp_path: Path, change: dict[str, Any], said: str
) -> None:
    """Signed, but not something ``nova incident handover`` would have written."""
    (bundle := tmp_path / "a.zip").write_bytes(b"bundle a")
    stated = {"text": "x\n  proved\x1b[2J", "basis": "supported", "source": OPERATOR, **change}

    lines = cause_lines(_statement(bundle, cause=OPERATOR, stated_cause=stated))

    assert said in " | ".join(lines)
    assert lines[0].startswith("the operator claims a cause, basis ")
    assert str(stated["basis"]) in lines[0] and "not checked: x\\n" in lines[0]
    assert not any("\n" in line or "\x1b" in line for line in lines)


@pytest.mark.parametrize("stated", [None, "the vendor", {}])
def test_a_malformed_cause_is_not_read_as_no_cause(tmp_path: Path, stated: Any) -> None:
    text = " | ".join(cause_lines(_statement(stated_cause=stated)))

    assert "states no cause" not in text
    assert "own fields disagree" in text


def test_both_outputs_show_a_cause_of_another_tool_with_our_limit(received: _Received) -> None:
    stated = {"text": "x", "basis": "supported", "source": OPERATOR, "verdict": "proved"}
    received.sign(_statement(received.a, cause=OPERATOR, stated_cause=stated))

    text = received.check(received.a)
    report = received.check(received.a, extra=("--format", "report"))

    for result in (text, report):
        assert result.exit_code == 0, result.output
        assert "basis supported, not checked: x" in result.output
        assert "called supported, but no evidence for it" in result.output
    assert f"  - {CAUSE_DOES_NOT_PROVE}\n" in report.output
    assert "does not know, not shown: stated_cause.verdict" in report.output

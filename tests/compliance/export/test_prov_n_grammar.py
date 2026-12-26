"""The PROV-N export is accepted by the W3C grammar.

No Python library parses PROV-N (``prov`` only writes it), so the productions of
https://www.w3.org/TR/2013/REC-prov-n-20130430/ that the export uses are written
out here, by their grammar numbers. Anything else is refused.
"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

import pytest
import yaml

from novafabric.compliance.export.prov_n import export_prov_n, prov_json_to_prov_n

# Terminals [52]-[62]. PN_CHARS_BASE is narrowed to ASCII: the export writes no more.
_PN_PREFIX = r"[A-Za-z](?:[A-Za-z0-9_.\-]*[A-Za-z0-9_\-])?"
_OTHERS = r"(?:[/@~&+*?#$!]|%[0-9A-Fa-f]{2}|\\[='(),\-:;\[\].])"
_PN_LOCAL = (
    rf"(?:[A-Za-z0-9_]|{_OTHERS})"
    rf"(?:(?:[A-Za-z0-9_\-.]|{_OTHERS})*(?:[A-Za-z0-9_\-]|{_OTHERS}))?"
)
_QNAME = rf"(?:(?:{_PN_PREFIX}:)?{_PN_LOCAL}|{_PN_PREFIX}:)"
_STRING = r"\"(?:[^\"\\\n\r]|\\[tbnrf\\\"'])*\""
_IRI = r"<[^<>\"{}|^`\\\x00-\x20]*>"
# [44] an xsd:dateTime; the day of the month is checked separately.
_TIME = (
    r"\d{4}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])"
    r"T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?"
    r"(?:Z|[+-](?:(?:0\d|1[0-3]):[0-5]\d|14:00))?"
)


class _Parser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.pos = 0
        self.prefixes = {"prov", "xsd"}  # predeclared

    def take(self, pattern: str) -> str | None:
        match = re.compile(rf"\s*({pattern})", re.ASCII).match(self.text, self.pos)
        if match is None:
            return None
        self.pos = match.end()
        return match.group(1)

    def need(self, pattern: str) -> str:
        token = self.take(pattern)
        assert token is not None, f"not PROV-N at {self.text[self.pos : self.pos + 80]!r}"
        return token

    def name(self) -> str:
        name = self.need(_QNAME)
        prefix, colon, _ = name.partition(":")
        assert not colon or prefix in self.prefixes, f"undeclared prefix in {name!r}"
        return name

    def name_or_marker(self) -> str:
        return "-" if self.take("-") else self.name()

    def time_or_marker(self) -> str:
        time = self.take(_TIME)
        if time is None:
            return self.need("-")
        date.fromisoformat(time[:10])
        return time

    def attributes(self) -> None:  # [4]-[6], [40]-[43]
        self.need(r"\[")
        if self.take(r"\]"):
            return
        while True:
            self.name()
            self.need("=")
            if self.take(_STRING):
                if self.take("%%"):
                    self.name()
                else:
                    self.take(r"@[A-Za-z]+(?:-[A-Za-z0-9]+)*")
            elif self.take("'"):
                self.name()
                self.need("'")
            else:
                self.need(r"-?\d+")
            if not self.take(","):
                break
        self.need(r"\]")

    def relation_id(self) -> None:  # [10]
        start = self.pos
        if self.take(rf"(?:-|{_QNAME})\s*;") is None:
            self.pos = start

    def statement(self, kind: str) -> None:
        self.need(r"\(")
        if kind == "entity":  # [3]
            self.name()
        elif kind == "activity":  # [7]
            self.name()
            start = self.pos
            if self.take(",") and not self.take(r"(?=\[)"):
                self.time_or_marker()
                self.need(",")
                self.time_or_marker()
            else:
                self.pos = start
        elif kind in ("wasGeneratedBy", "used"):  # [9], [12]
            self.relation_id()
            self.name()
            start = self.pos
            if self.take(",") and not self.take(r"(?=\[)"):
                self.name_or_marker()
                self.need(",")
                self.time_or_marker()
            else:
                self.pos = start
        else:  # [17] wasDerivedFrom
            self.relation_id()
            self.name()
            self.need(",")
            self.name()
            start = self.pos
            if self.take(",") and not self.take(r"(?=\[)"):
                self.name_or_marker()
                self.need(",")
                self.name_or_marker()
                self.need(",")
                self.name_or_marker()
            else:
                self.pos = start
        if self.take(","):
            self.attributes()
        self.need(r"\)")


def _parse(text: str) -> list[str]:
    """The statement kinds of a PROV-N document; fails on anything the grammar refuses."""
    parser = _Parser(text)
    parser.need("document")
    while parser.take(r"prefix\b"):  # [46]
        prefix = parser.need(_PN_PREFIX)
        assert prefix not in ("prov", "xsd"), f"{prefix} must not be declared (section 3.7.4)"
        parser.need(_IRI)
        parser.prefixes.add(prefix)
    kinds: list[str] = []
    while not parser.take("endDocument"):
        kind = parser.need("entity|activity|wasGeneratedBy|used|wasDerivedFrom")
        parser.statement(kind)
        kinds.append(kind)
    assert not parser.text[parser.pos :].strip(), "text after endDocument"
    return kinds


@pytest.mark.parametrize(
    "statement",
    [
        "used(nf:u; nf:a, nf:e)",
        "wasGeneratedBy(nf:g; nf:e, nf:a)",
        "entity(nf:-a)",
        "entity(nf:a.)",
        "activity(nf:a, 2026-13-01T00:00:00Z, -)",
        "activity(nf:a, 2026-02-30T00:00:00Z, -)",
        "entity(ex:a)",
    ],
)
def test_the_check_refuses_what_the_grammar_refuses(statement: str) -> None:
    with pytest.raises((AssertionError, ValueError)):
        _parse(f"document\n prefix nf <https://example.org/>\n {statement}\nendDocument\n")


def _capsule(tmp_path: Path) -> Path:
    capsule = tmp_path / "01HGRAMMAR0000000000000001"
    capsule.mkdir()
    manifest = {
        "run_id": "01HGRAMMAR0000000000000001",
        "created_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-02-30T00:00:00Z",  # no such day
        "command": ["sh", "-c", 'echo "a\\b"\n\r\tdone'],
        "exit_code": 0,
        "evidence_digests": {"stdout.txt": {"sha256": "ab", "size_bytes": 2}},
    }
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    edges = [
        {
            "edge_type": "consumed",
            "source": {"kind": "run", "run_id": "r2"},
            "target": {"kind": "asset", "asset_ref": "data@v1"},
        },
        {
            "edge_type": "produced_by",
            "source": {
                "kind": "artifact",
                "artifact_ref": {"capsule_run_id": "r3", "path": "out.bin"},
            },
            "target": {"kind": "run", "run_id": "-r3."},
        },
        {"edge_type": "used", "source": "-leading", "target": "x", "run_id": "."},
        {"edge_type": "generated", "source": "act", "target": "trailing."},
        {"edge_type": "derived_from", "source": "-", "target": "..", "run_id": "-"},
    ]
    (capsule / "lineage.jsonl").write_text(
        "".join(json.dumps(edge) + "\n" for edge in edges), encoding="utf-8"
    )
    return capsule


def test_every_statement_kind_of_an_export_parses(tmp_path: Path) -> None:
    kinds = _parse(export_prov_n(_capsule(tmp_path)))

    assert set(kinds) == {"entity", "activity", "wasGeneratedBy", "used", "wasDerivedFrom"}


def test_usage_and_generation_carry_the_time_marker() -> None:
    text = prov_json_to_prov_n(
        {
            "used": {"nf:u": {"prov:activity": "nf:a", "prov:entity": "nf:e"}},
            "wasGeneratedBy": {"nf:g": {"prov:entity": "nf:e", "prov:activity": "nf:a"}},
        }
    )

    assert "used(nf:u; nf:a, nf:e, -)" in text
    assert "wasGeneratedBy(nf:g; nf:e, nf:a, -)" in text


def test_a_name_the_grammar_cannot_start_or_end_with_is_escaped() -> None:
    text = prov_json_to_prov_n({"prefix": {"nf": "https://example.org/"}, "entity": {"nf:-a.": {}}})

    assert r"entity(nf:\-a\.)" in text
    assert _parse(text) == ["entity"]

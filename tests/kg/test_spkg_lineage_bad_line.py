"""A malformed ``lineage.jsonl`` line is a named refusal, never a traceback.

``read_lineage_edges`` feeds ``nova kg build-provenance``, ``nova kg build``,
``nova kg detect``, ``attack-path``, ``blast-radius`` and their ``/api/kg/*``
routes. A line that was not JSON raised a bare ``JSONDecodeError``, a non-object
line an ``AttributeError`` and a string ``source`` crashed later inside the
graph builders: each a traceback in the CLI and a 500 from the server. It now
raises ``CapsuleRequiredFileError`` naming the line, which the CLI root turns
into one ``error:`` line and exit 2, and the server into a 422.

``read_lineage_edges`` needs no optional extra, so nothing here is skipped.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from novafabric._capsule_fs import CapsuleRequiredFileError
from novafabric.kg.spkg.provo_mapping import read_lineage_edges

_GOOD = {
    "edge_type": "produced",
    "source": {"kind": "run", "ref": "r1"},
    "target": {"kind": "artifact", "ref": "a1"},
}


def _capsule(tmp_path: Path, *lines: str) -> Path:
    cap = tmp_path / "cap"
    cap.mkdir()
    (cap / "lineage.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return cap


@pytest.mark.parametrize(
    ("bad", "fragment"),
    [
        ("{not json", "not JSON"),
        ("[1, 2]", "a JSON list, not an object"),
        ('"edge"', "a JSON str, not an object"),
        ("42", "a JSON int, not an object"),
        (json.dumps({**_GOOD, "source": "run:r1"}), "'source' is not an object"),
        (json.dumps({**_GOOD, "target": ["artifact", "a1"]}), "'target' is not an object"),
    ],
)
def test_bad_line_is_refused_with_its_number(tmp_path: Path, bad: str, fragment: str) -> None:
    cap = _capsule(tmp_path, json.dumps(_GOOD), "", bad)
    with pytest.raises(CapsuleRequiredFileError) as info:
        read_lineage_edges(cap)
    assert info.value.rel == "lineage.jsonl"
    assert "line 3" in str(info.value)
    assert fragment in str(info.value)
    # The message names the capsule-relative file only, never the server path.
    assert str(tmp_path) not in str(info.value)


def test_good_lines_still_parse(tmp_path: Path) -> None:
    null_ends = {"edge_type": "used", "source": None, "target": None}
    cap = _capsule(tmp_path, json.dumps(_GOOD), "   ", json.dumps(null_ends))
    edges = read_lineage_edges(cap)
    assert [e["edge_type"] for e in edges] == ["produced", "used"]
    assert [e["capsule_run_id"] for e in edges] == ["cap", "cap"]


def test_absent_lineage_is_still_no_edges(tmp_path: Path) -> None:
    cap = tmp_path / "cap"
    cap.mkdir()
    assert read_lineage_edges(cap) == []


def test_cli_detect_exits_2_without_a_traceback(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from novafabric.cli.main import app

    cap = _capsule(tmp_path, json.dumps(_GOOD), "{not json")
    result = CliRunner().invoke(app, ["kg", "detect", str(cap)])
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)
    assert "lineage.jsonl line 2" in result.output

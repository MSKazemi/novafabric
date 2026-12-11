"""A non-integer ``exit_code``/``size_bytes`` in ``capsule.yaml`` is dropped, not a crash.

``capsule_manifest_to_provo`` (behind ``nova kg build-provenance`` and ``nova kg
build``) called ``int()`` on both fields: ``exit_code: killed`` raised
``ValueError``, ``.nan`` ``ValueError``, ``.inf`` ``OverflowError`` and a list
``TypeError`` (a traceback), while ``1.5`` was silently truncated to ``1`` and
``true`` became ``1``. Like an unparseable timestamp, a value that is not a whole
number is now left out of the graph.

Requires the optional ``spkg`` extra (rdflib + pyshacl); skipped otherwise.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("rdflib")
pytest.importorskip("pyshacl")

from rdflib import Namespace  # noqa: E402

from novafabric.kg.spkg import ontology  # noqa: E402
from novafabric.kg.spkg.provo_mapping import (  # noqa: E402
    _xsd_integer,
    capsule_manifest_to_provo,
    validate_provo,
)

NF = Namespace(ontology.NF)


def _capsule(tmp_path: Path, exit_code: Any, size_bytes: Any) -> Path:
    cap = tmp_path / "cap"
    cap.mkdir()
    manifest = {
        "run_id": "r1",
        "created_at": "2026-12-11T00:00:00Z",
        "finished_at": "2026-12-11T00:01:00Z",
        "exit_code": exit_code,
        "evidence_digests": {"trace.jsonl": {"sha256": "ab" * 32, "size_bytes": size_bytes}},
    }
    (cap / "capsule.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    return cap


@pytest.mark.parametrize(
    "bad", ["killed", float("nan"), float("inf"), 1.5, True, [0], {"code": 0}, "1e3", ""]
)
def test_non_integer_fields_are_dropped(tmp_path: Path, bad: Any) -> None:
    graph = capsule_manifest_to_provo(_capsule(tmp_path, bad, bad))
    assert list(graph.objects(None, NF.exitCode)) == []
    assert list(graph.objects(None, NF.sizeBytes)) == []
    # The rest of the manifest provenance is still there, and still valid.
    assert list(graph.objects(None, NF.filename)) != []
    conforms, report = validate_provo(graph)
    assert conforms, report


@pytest.mark.parametrize(("value", "expected"), [(0, 0), (137, 137), (2.0, 2), ("-1", -1)])
def test_whole_numbers_are_kept(tmp_path: Path, value: Any, expected: int) -> None:
    graph = capsule_manifest_to_provo(_capsule(tmp_path, value, value))
    assert [o.toPython() for o in graph.objects(None, NF.exitCode)] == [expected]
    assert [o.toPython() for o in graph.objects(None, NF.sizeBytes)] == [expected]


def test_xsd_integer_rejects_bool_and_overlong_text() -> None:
    assert _xsd_integer(False) is None
    assert _xsd_integer("9" * 31) is None
    assert _xsd_integer(" 7 ") == 7
    assert _xsd_integer(None) is None

"""``get_capsule_lineage``: one capsule's own lineage, structure only (issue #244).

The tool reads the capsule's ``lineage.jsonl`` and the manifest's run links, never
the registry lineage store outside the scope. Each returned value is either exactly
what was recorded, when it has the form its field allows (an enum member, an id-shaped
token, a timestamp, a capsule-relative file name), or it is left out and its field
named. Free-form blocks are always withheld. Unusable lines are counted, never echoed.
Pages parse only their own lines, and no seal is checked.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.mcp import evidence_tools
from novafabric.mcp.evidence_tools import EvidenceScope, EvidenceToolError

from .conftest import PROMPT, SECRET, snapshot, write_capsule

#: A record shaped like the golden v0.109.0 capsule's lineage.jsonl.
GOLDEN_EDGE: dict[str, Any] = {
    "schema_version": "0.1.0",
    "edge_id": "01M8Z7FD4SZ5R7GPW1ATTDGNVB",
    "edge_type": "consumed",
    "source": {"kind": "run", "run_id": "01M8Z7FAMBWQH73PH4WBQJNTJQ"},
    "target": {
        "kind": "asset",
        "asset_ref": "evidencelab-service-incident@1.0.0",
        "registry": "local",
    },
    "direction": "source_to_target",
    "created_at": "2026-12-04T00:32:42.137228Z",
    "emitter": {"name": "novafabric", "version": "0.109.0"},
    "confidence": "observed",
    "capsule_run_id": "01M8Z7FAMBWQH73PH4WBQJNTJQ",
    "facets": {"status_at_consumption": "development"},
    "evidence_refs": ["assets.jsonl"],
}


def edge(i: int, **extra: Any) -> dict[str, Any]:
    record = dict(GOLDEN_EDGE, edge_id=f"e{i:04d}")
    record.update(extra)
    return record


def write_lineage(capsule: Path, lines: list[object]) -> None:
    text = "".join(
        (line if isinstance(line, str) else json.dumps(line, ensure_ascii=False)) + "\n"
        for line in lines
    )
    (capsule / "lineage.jsonl").write_text(text, encoding="utf-8")


def withheld(result: dict[str, Any]) -> set[str]:
    return set(result["withheld_edge_fields"]["names"])


def test_a_real_edge_is_returned_exactly_minus_free_form_blocks(runs: Path) -> None:
    capsule = write_capsule(runs, "r1", parent_run_id="p-1", replay_mode="mocked")
    write_lineage(capsule, [GOLDEN_EDGE])
    result = EvidenceScope.from_paths([runs]).get_capsule_lineage("r1")
    assert result["lineage_file"] == "present"
    assert result["count"] == 1 and result["next_cursor"] is None
    expected = {k: v for k, v in GOLDEN_EDGE.items() if k != "facets"}
    expected["target"] = {k: v for k, v in GOLDEN_EDGE["target"].items() if k != "registry"}
    assert result["edges"] == [expected]
    assert result["withheld_edge_fields"] == {
        "names": ["facets", "target.registry"],
        "count": 2,
        "truncated": False,
    }
    assert result["run_links"] == {"parent_run_id": "p-1", "replay_mode": "mocked"}
    assert result["withheld_run_links"] == []
    assert result["signature_checked"] is False
    assert "registry" in result["basis"] and "verify_capsule" in result["basis"]


def test_every_edge_the_real_writer_produces_is_returned_whole(runs: Path) -> None:
    """``LineageWriter`` edges: consumed (typed, pinned ref), produced_by, replayed_from."""
    from novafabric.lineage._writer import LineageWriter

    capsule = write_capsule(
        runs,
        "r1",
        run_id="01M8Z7FAMBWQH73PH4WBQJNTJQ",
        outputs=["out/model.bin"],
        replay_of_run_id="01M8Z7FD4SZ5R7GPW1ATTDGNVC",
        replay_mode="mocked",
    )
    (capsule / "assets.jsonl").write_text(
        json.dumps({"asset_ref": "model:foo@1.0.0+sha256:abc", "registry": "local"}) + "\n"
    )
    writer = LineageWriter(capsule, "01M8Z7FAMBWQH73PH4WBQJNTJQ", version="0.110.0.dev3+g1a2b3c")
    writer.write(writer.infer())
    written = [
        json.loads(line) for line in (capsule / "lineage.jsonl").read_text().splitlines() if line
    ]
    result = EvidenceScope.from_paths([runs]).get_capsule_lineage("r1")
    types = [e["edge_type"] for e in result["edges"]]
    assert {"consumed", "produced_by", "replayed_from"} <= set(types)
    assert result["count"] == len(written) and result["skipped_lines"] == 0
    for shown, record in zip(result["edges"], written, strict=True):
        for key in evidence_tools._EDGE_CHECKS:
            assert shown.get(key) == record.get(key), key
        assert shown["emitter"] == record["emitter"]
        for end in ("source", "target"):
            expected = {k: v for k, v in record[end].items() if k in evidence_tools.ENDPOINT_FIELDS}
            assert shown[end] == expected
    consumed = result["edges"][types.index("consumed")]
    assert consumed["target"]["asset_ref"] == "model:foo@1.0.0+sha256:abc"
    # Only the free-form slots are withheld from real edges.
    assert withheld(result) <= {"facets", "source.artifact_ref", "target.registry"}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("edge_id", PROMPT + " said hi"),
        ("edge_id", f"key {SECRET}"),
        ("edge_type", "see /home/user/private/notes.txt"),
        ("direction", "left"),
        ("confidence", 3),
        ("created_at", "file:/etc/passwd"),
        ("capsule_run_id", "~/home-relative"),
        ("schema_version", "1.0.0 /etc/shadow"),
    ],
)
def test_a_value_outside_its_form_is_withheld_by_name(
    runs: Path, field: str, value: object
) -> None:
    write_lineage(write_capsule(runs, "r1"), [edge(1, **{field: value})])
    result = EvidenceScope.from_paths([runs]).get_capsule_lineage("r1")
    assert field not in result["edges"][0]
    assert field in withheld(result)
    if isinstance(value, str):
        assert value not in json.dumps(result)


@pytest.mark.parametrize(
    "value",
    [
        " /home/user/.ssh/id_rsa",
        "/etc/passwd",
        "C:\\Users\\x\\secret.txt",
        "C:foo\\bar",
        "\\\\host\\share\\x",
        "../../etc/passwd",
        "file:/etc/passwd",
        "https://registry.internal.example/a@1",
        "data:text/plain;base64,SGk=",
        "user@host:/srv/x",
        "build-host-7:5432/db",
        "two words",
    ],
)
def test_path_url_and_host_shaped_ids_are_withheld(runs: Path, value: str) -> None:
    target = {"kind": "asset", "asset_ref": value}
    source = {"kind": "run", "run_id": value}
    write_lineage(write_capsule(runs, "r1"), [edge(1, source=source, target=target)])
    result = EvidenceScope.from_paths([runs]).get_capsule_lineage("r1")
    assert result["edges"][0]["source"] == {"kind": "run"}
    assert result["edges"][0]["target"] == {"kind": "asset"}
    assert {"source.run_id", "target.asset_ref"} <= withheld(result)
    assert value not in json.dumps(result)


def test_free_form_blocks_emitter_extras_and_odd_keys_never_appear(
    tmp_path: Path, runs: Path
) -> None:
    capsule = write_capsule(runs, "r1")
    hostile = edge(
        1,
        facets={"prompt": PROMPT},
        attributes={"k": SECRET},
        emitter={"name": "novafabric", "version": "1.0.0", "host": "build-host-7"},
        source={"kind": "artifact", "artifact_ref": {"uri": f"file://{tmp_path}/x"}},
        target={"kind": "external", "registry": "https://registry.internal.example"},
        evidence_refs=[str(tmp_path / "abs.jsonl"), f"note-{SECRET}", 7, "model-calls.jsonl"],
        **{f"{PROMPT} key": 1, "prompt": PROMPT},
    )
    write_lineage(capsule, [hostile])
    result = EvidenceScope.from_paths([runs]).get_capsule_lineage("r1")
    text = json.dumps(result)
    for leaked in (PROMPT, SECRET, str(tmp_path), "registry.internal.example", "build-host-7"):
        assert leaked not in text
    (shown,) = result["edges"]
    assert shown["emitter"] == {"name": "novafabric", "version": "1.0.0"}
    # A file-name-shaped ref is kept, with the secret in it masked like any other value.
    assert shown["evidence_refs"] == ["note-[REDACTED:openai-api-key]", "model-calls.jsonl"]
    assert withheld(result) == {
        evidence_tools.UNNAMED_FIELD,
        "attributes",
        "emitter.host",
        "evidence_refs",
        "facets",
        "prompt",
        "source.artifact_ref",
        "target.registry",
    }


def test_a_long_evidence_ref_list_is_capped_and_named(
    runs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(evidence_tools, "MAX_ITEMS", 3)
    refs = [f"f{i}.jsonl" for i in range(5)]
    write_lineage(write_capsule(runs, "r1"), [edge(1, evidence_refs=refs)])
    result = EvidenceScope.from_paths([runs]).get_capsule_lineage("r1")
    assert result["edges"][0]["evidence_refs"] == refs[:3]
    assert "evidence_refs" in withheld(result)


def test_unusable_lines_are_counted_never_echoed(runs: Path) -> None:
    capsule = write_capsule(runs, "r1")
    write_lineage(
        capsule,
        [
            edge(1),
            f"not json {PROMPT}",
            "[1, 2]",
            "[" * 100_000,  # deeper than the JSON parser recurses
            json.dumps({"edge_id": "no-endpoints"}),
            edge(2),
            "",
        ],
    )
    result = EvidenceScope.from_paths([runs]).get_capsule_lineage("r1")
    assert [e["edge_id"] for e in result["edges"]] == ["e0001", "e0002"]
    assert result["skipped_lines"] == 4  # the blank line is not counted
    assert PROMPT not in json.dumps(result)


def test_a_line_separator_inside_a_value_does_not_split_an_edge(runs: Path) -> None:
    """The writer records non-ASCII text as is; U+2028 and U+0085 are not line ends."""
    record = edge(1, facets={"note": "a\u2028b\x85c\x1cd"})
    write_lineage(write_capsule(runs, "r1"), [record])
    result = EvidenceScope.from_paths([runs]).get_capsule_lineage("r1")
    assert result["count"] == 1 and result["skipped_lines"] == 0


def test_edges_are_paged_and_each_page_parses_only_its_own_lines(
    runs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = write_capsule(runs, "r1")
    write_lineage(capsule, [edge(i) for i in range(5)])
    scope = EvidenceScope.from_paths([runs])
    parsed: list[str] = []
    real_loads = json.loads

    def counting_loads(text: str) -> Any:
        parsed.append(text)
        return real_loads(text)

    monkeypatch.setattr(evidence_tools.json, "loads", counting_loads)
    first = scope.get_capsule_lineage("r1", limit=2)
    assert [e["edge_id"] for e in first["edges"]] == ["e0000", "e0001"]
    assert first["count"] == 2 and isinstance(first["next_cursor"], str)
    assert len(parsed) == 2  # the rest of the file was not parsed
    second = scope.get_capsule_lineage("r1", cursor=first["next_cursor"], limit=2)
    third = scope.get_capsule_lineage("r1", cursor=second["next_cursor"], limit=2)
    assert [e["edge_id"] for e in second["edges"] + third["edges"]] == ["e0002", "e0003", "e0004"]
    assert third["next_cursor"] is None
    assert len(parsed) == 5


def test_a_page_that_ends_on_the_last_edge_has_no_next_cursor(runs: Path) -> None:
    write_lineage(write_capsule(runs, "r1"), [edge(1), edge(2), ""])
    result = EvidenceScope.from_paths([runs]).get_capsule_lineage("r1", limit=2)
    assert result["count"] == 2 and result["next_cursor"] is None


@pytest.mark.parametrize(
    ("arguments", "code"),
    [
        ({"cursor": "e:x"}, "invalid_argument"),
        ({"cursor": "e:\u00b2"}, "invalid_argument"),  # isdigit() but not a decimal
        ({"cursor": "e:" + "9" * 5000}, "invalid_argument"),
        ({"cursor": "e:999999"}, "invalid_argument"),  # past the end of the file
        ({"cursor": "e:3"}, "invalid_argument"),  # not at the start of a line
        ({"cursor": "e:-1"}, "invalid_argument"),
        ({"cursor": 3}, "invalid_argument"),
        ({"limit": 0}, "invalid_argument"),
        ({"limit": 201}, "invalid_argument"),
        ({"capsule": "../r1"}, "invalid_argument"),
        ({"capsule": "missing"}, "capsule_not_found"),
    ],
)
def test_bad_arguments_are_refused(runs: Path, arguments: dict[str, Any], code: str) -> None:
    write_lineage(write_capsule(runs, "r1"), [edge(1)])
    call = {"capsule": "r1", **arguments}
    with pytest.raises(EvidenceToolError) as info:
        EvidenceScope.from_paths([runs]).get_capsule_lineage(**call)
    assert info.value.code == code


def test_a_page_stops_after_the_scan_limit_and_resumes(
    runs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(evidence_tools, "MAX_LINEAGE_SCAN_LINES", 3)
    write_lineage(write_capsule(runs, "r1"), ["{}", "{}", "{}", "{}", edge(1)])
    scope = EvidenceScope.from_paths([runs])
    first = scope.get_capsule_lineage("r1")
    assert first["edges"] == [] and first["skipped_lines"] == 3
    assert isinstance(first["next_cursor"], str)
    second = scope.get_capsule_lineage("r1", cursor=first["next_cursor"])
    assert [e["edge_id"] for e in second["edges"]] == ["e0001"]
    assert second["skipped_lines"] == 1 and second["next_cursor"] is None


def test_a_leading_byte_order_mark_does_not_lose_the_first_edge(runs: Path) -> None:
    capsule = write_capsule(runs, "r1")
    (capsule / "lineage.jsonl").write_bytes(b"\xef\xbb\xbf" + json.dumps(edge(1)).encode() + b"\n")
    result = EvidenceScope.from_paths([runs]).get_capsule_lineage("r1")
    assert result["count"] == 1 and result["skipped_lines"] == 0


def test_a_null_run_link_is_absent_not_withheld(runs: Path) -> None:
    write_capsule(runs, "r1", session_id=None, parent_run_id="p-1")
    result = EvidenceScope.from_paths([runs]).get_capsule_lineage("r1")
    assert result["run_links"] == {"parent_run_id": "p-1"}
    assert result["withheld_run_links"] == []


def test_a_capsule_without_lineage_says_so(runs: Path) -> None:
    write_capsule(runs, "r1", replay_of_run_id="orig-1", session_id="s-1")
    result = EvidenceScope.from_paths([runs]).get_capsule_lineage("r1")
    assert result["lineage_file"] == "absent"
    assert result["edges"] == [] and result["count"] == 0 and result["next_cursor"] is None
    assert result["run_links"] == {"replay_of_run_id": "orig-1", "session_id": "s-1"}


def test_a_run_link_outside_its_form_is_withheld_by_name(runs: Path) -> None:
    write_capsule(runs, "r1", parent_run_id=f"/home/x {PROMPT}", session_id="s-1")
    result = EvidenceScope.from_paths([runs]).get_capsule_lineage("r1")
    assert result["run_links"] == {"session_id": "s-1"}
    assert result["withheld_run_links"] == ["parent_run_id"]
    assert PROMPT not in json.dumps(result)


def test_a_linked_special_or_oversized_lineage_file_is_unusable_not_read(
    tmp_path: Path, runs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = tmp_path / "outside.jsonl"
    outside.write_text(json.dumps(edge(9, edge_id="OUTSIDE-EDGE")) + "\n")
    (write_capsule(runs, "linked") / "lineage.jsonl").symlink_to(outside)
    os.mkfifo(write_capsule(runs, "fifo") / "lineage.jsonl")
    write_lineage(write_capsule(runs, "big"), [edge(i) for i in range(50)])
    monkeypatch.setattr(evidence_tools, "MAX_LINEAGE_BYTES", 1024)
    scope = EvidenceScope.from_paths([runs])
    for name in ("linked", "fifo", "big"):
        result = scope.get_capsule_lineage(name)
        assert result["lineage_file"] == "unusable", name
        assert result["edges"] == []
        assert "OUTSIDE-EDGE" not in json.dumps(result)


def test_a_sealed_capsule_reads_run_links_from_the_signed_payload(
    runs: Path, sealed: Callable[[Path, str], Path]
) -> None:
    capsule = sealed(runs, "r1")
    data = yaml.safe_load((capsule / "capsule.yaml").read_text())
    data["parent_run_id"] = "forged-parent"
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(data))
    result = EvidenceScope.from_paths([runs]).get_capsule_lineage("r1")
    assert result["sealed"] is True
    assert result["manifest_source"] == ".seal/manifest.dsse"
    assert "parent_run_id" not in result["run_links"]


def test_the_enums_match_the_lineage_edge_schema() -> None:
    schema_path = Path(__file__).resolve().parents[2] / "schemas" / "lineage-edge.schema.json"
    schema = json.loads(schema_path.read_text())
    props = schema["properties"]
    edge_type = props["edge_type"]
    assert evidence_tools.EDGE_TYPES == {*edge_type["enum"], *edge_type["x-deprecated-values"]}
    assert evidence_tools.EDGE_DIRECTIONS == set(props["direction"]["enum"])
    assert evidence_tools.EDGE_CONFIDENCES == set(props["confidence"]["enum"])
    assert evidence_tools.ENDPOINT_KINDS == set(props["source"]["properties"]["kind"]["enum"])
    assert evidence_tools.ENDPOINT_KINDS == set(props["target"]["properties"]["kind"]["enum"])


def test_the_tool_writes_nothing(runs: Path) -> None:
    write_lineage(write_capsule(runs, "r1"), [edge(1)])
    before = snapshot(runs)
    EvidenceScope.from_paths([runs]).get_capsule_lineage("r1")
    assert snapshot(runs) == before

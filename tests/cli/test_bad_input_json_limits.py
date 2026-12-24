"""JSON the decoder refuses for its size or depth is bad input, not a crash.

Python's decoder has two limits that are not a ``JSONDecodeError``: too deep a nesting is a
``RecursionError`` and a number of more than 4,300 digits a plain ``ValueError``. Most
commands catch only the first kind. The commands here were found by giving such a file to
every command of the tree.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

DEEP = "[" * 100_000
LONG_NUMBER = '{"schema_version": 1' + "0" * 5_000 + "}"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home" / "nf"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "home" / "audit.jsonl"))
    monkeypatch.chdir(tmp_path)


def _one_line_refusal(args: list[str], *words: str) -> None:
    result = runner.invoke(app, args)
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code not in (0, None), result.output
    for word in words:
        assert word in result.output


COMMANDS = [
    "migrate-format --facet FILE",
    "export-compliance iso42001 --catalog FILE",
    "export-compliance pmm --system x --findings FILE --occurred-at x",
    "evidence check-admissibility FILE",
    "passport verify FILE",
    "export-public-annex-viii FILE",
    "export-foia FILE",
    "export-public-incident FILE",
    "trust-radar FILE",
    "assure-canary record --run FILE",
]
#: These already refused a long number; only the depth got through.
DEEP_ONLY = [
    "preservation ltv verify --facet FILE",
    "preservation reseal verify --facet FILE",
    "verify-envelope --key FILE FILE",
    "cost attribute FILE",
    "passport issue FILE",
]


@pytest.mark.parametrize(
    ("command", "text"),
    [
        *(pytest.param(c, DEEP, id=f"deep: {c}") for c in [*COMMANDS, *DEEP_ONLY]),
        *(pytest.param(c, LONG_NUMBER, id=f"long number: {c}") for c in COMMANDS),
    ],
)
def test_json_past_a_decoder_limit_is_one_line(command: str, text: str, tmp_path: Path) -> None:
    path = tmp_path / "in.json"
    path.write_text(text, encoding="utf-8")
    _one_line_refusal([str(path) if a == "FILE" else a for a in command.split()], "error: ")


def test_another_recursion_or_value_error_is_still_a_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the decoder's own limits are bad input; a defect of ours stays visible."""
    from novafabric.cli.main import _json_input_error

    def _loop(n: int) -> int:
        return _loop(n + 1)

    for make in (lambda: _loop(0), lambda: int("x")):
        with pytest.raises((RecursionError, ValueError)) as caught:
            make()
        assert _json_input_error(caught.value) is None


@pytest.mark.parametrize("data", [b"\xff\xfe\x00garbage", b"", b"not a key"])
def test_keygen_reports_a_damaged_key_and_leaves_it(data: bytes) -> None:
    from novafabric.trust.keyring import key_path_for

    path = key_path_for("alice")
    path.parent.mkdir(parents=True)
    path.write_bytes(data)
    _one_line_refusal(["promote", "keygen", "--identity", "alice"], "error: ", path.name)
    assert path.read_bytes() == data


def test_a_deep_line_in_the_audit_log_is_a_corrupt_line_like_any_other(tmp_path: Path) -> None:
    from novafabric.audit import AuditLog

    log = tmp_path / "home" / "audit.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text(DEEP + "\n", encoding="utf-8")
    result = runner.invoke(app, ["hold", "create", "reg", "--reason", "x"])
    assert result.exit_code == 0, (result.output, result.exception)
    assert any("line 1" in e for e in AuditLog(log).verify())


@pytest.mark.parametrize("line", [DEEP, "[1, 2]", LONG_NUMBER])
def test_suggest_register_skips_a_tool_line_it_cannot_use(line: str, tmp_path: Path) -> None:
    capsule = tmp_path / "capsules" / "01ARZ3NDEKTSV4RRFFQ69G5FAV"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text("run_id: 01ARZ3NDEKTSV4RRFFQ69G5FAV\n")
    good = '{"tool_name": "lookup"}\n'
    (capsule / "tool-calls.jsonl").write_text(good + line + "\n" + good, encoding="utf-8")
    result = runner.invoke(app, ["suggest-register", str(capsule), "--draft-only"])
    assert result.exit_code == 0, (result.output, result.exception)
    assert "lookup" in result.output


@pytest.mark.parametrize("line", [DEEP, LONG_NUMBER])
def test_siem_export_reports_a_line_past_a_decoder_limit(line: str, tmp_path: Path) -> None:
    from novafabric.audit.siem_export import _last_object_line, export_entries

    log = tmp_path / "audit.jsonl"
    log.write_text('{"event_type": "x"}\n' + line + "\n", encoding="utf-8")
    result = export_entries(source="audit", fmt="jsonl", out=io.StringIO(), path=log)
    assert any("line 2: invalid JSON" in e for e in result.chain_errors)
    assert _last_object_line(log.read_bytes()) == '{"event_type": "x"}'


_BOM = {"bomFormat": "CycloneDX", "specVersion": "1.7", "serialNumber": "urn:uuid:x"}


@pytest.mark.parametrize(
    ("part", "error"),
    [
        ({"metadata": 7}, "metadata must be an object"),
        ({"metadata": {"properties": 7}}, "metadata.properties must be a list"),
        ({"metadata": {"properties": [7]}}, "metadata.properties[0] must be an object"),
        (
            {"metadata": {"properties": [{"name": "novafabric:tlp", "value": ["RED"]}]}},
            "invalid novafabric:tlp marker",
        ),
        ({"components": [7]}, "components[0] must be an object"),
        (
            {
                "components": [
                    {"bom-ref": "m", "name": "m", "type": "machine-learning-model", "hashes": [7]}
                ]
            },
            "component m: hashes[0] must be an object",
        ),
        (
            {
                "components": [
                    {
                        "bom-ref": "m",
                        "name": "m",
                        "type": "machine-learning-model",
                        "hashes": [{"alg": ["SHA-256"]}],
                    }
                ]
            },
            "component m: unsupported hash alg",
        ),
        (
            {"components": [{"bom-ref": "m", "name": "m", "externalReferences": 7}]},
            "component m: externalReferences must be a list",
        ),
    ],
)
def test_aibom_validate_names_a_part_of_the_wrong_type(
    part: dict[str, object], error: str, tmp_path: Path
) -> None:
    bom = tmp_path / "bom.json"
    bom.write_text(json.dumps(_BOM | part), encoding="utf-8")
    result = CliRunner().invoke(app, ["aibom", "validate", str(bom), "--json"])
    assert result.exit_code == 1, result.output
    payload = json.loads(result.output)
    assert payload["valid"] is False
    assert any(error in e for e in payload["errors"]), payload["errors"]


def test_kg_build_refuses_a_path_that_is_not_its_store(tmp_path: Path) -> None:
    pytest.importorskip("kuzu")
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("schema_version: 1.0.0\nrun_id: r1\n", encoding="utf-8")
    (capsule / "lineage.jsonl").write_text("", encoding="utf-8")
    store = tmp_path / "notes.txt"
    store.write_text("not a graph store, but a file worth keeping\n", encoding="utf-8")
    result = CliRunner().invoke(app, ["kg", "build", str(capsule), "--path", str(store)])
    assert result.exit_code == 1, result.output
    assert "Error: cannot open the graph store" in result.output
    assert "notes.txt" in result.output.replace("\n", "")
    assert store.read_text(encoding="utf-8").startswith("not a graph store")

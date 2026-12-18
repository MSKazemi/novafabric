"""Imports of foreign Inspect logs must not copy secret-shaped strings into a capsule.

All values are synthetic; the keys are AWS's documented example keys, split so
that repository scanners do not read them as live ones.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.eval.inspect_eval_log import (
    EVAL_LEDGER_PATH,
    SecretsFoundError,
    export_eval_archive,
    import_eval_archive,
)
from novafabric.eval.inspect_interop import InspectLogError, import_inspect_data

KEY = "AKIA" + "IOSFODNN7EXAMPLE"
OTHER_KEY = "AKIA" + "I44QH4DHBEXAMPLE"
HEX_ID = "9e107d9d372bb6826bd81d3542a419d6"  # an md5-style dataset id, not a secret


def _header() -> dict[str, Any]:
    return {
        "version": 2,
        "status": f"error {KEY}",
        "eval": {
            "task": f"demo/{KEY}",
            "task_id": KEY,
            "run_id": KEY,
            "model": f"mockllm/{KEY}",
            "dataset": {"name": KEY},
            "created": "2026-01-01T00:00:00+00:00",
            "task_args": {"api": KEY},
        },
        "results": {
            "scores": [{"scorer": KEY, "metrics": {KEY: {"value": 1.0}}}],
            "note": KEY,
        },
        KEY: "header key",
    }


def _sample(sample_id: str) -> dict[str, Any]:
    return {
        "id": sample_id,
        "epoch": 1,
        "uuid": KEY,
        KEY: "sample key",
        "scores": {f"scorer-{KEY}": {"value": KEY}},
    }


def _archive(path: Path, header: dict[str, Any], samples: list[dict[str, Any]]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("header.json", json.dumps(header))
        for sample in samples:
            zf.writestr(f"samples/{sample['id']}_epoch_1.json", json.dumps(sample))
        zf.writestr(f"extra/{KEY}.bin", b"x")
    return path


def _files_containing(root: Path, needle: str) -> list[str]:
    return sorted(
        str(p.relative_to(root))
        for p in root.rglob("*")
        if p.is_file() and needle.encode() in p.read_bytes()
    )


def test_default_eval_import_writes_the_secret_to_no_capsule_file(tmp_path: Path) -> None:
    capsule = tmp_path / "capsule"
    source = _archive(tmp_path / "log.eval", _header(), [_sample(KEY)])
    report = import_eval_archive(source, capsule)
    assert _files_containing(capsule, KEY) == []
    assert KEY not in report.result.model_dump_json()


def test_json_bridge_result_carries_no_secret() -> None:
    log = {**_header(), "samples": [_sample(KEY)]}
    result = import_inspect_data(log, "log.json")
    assert KEY not in result.model_dump_json()
    assert "[REDACTED:" in result.model_dump_json()


def test_cli_import_writes_the_secret_to_no_capsule_file(tmp_path: Path) -> None:
    log = tmp_path / "log.json"
    log.write_text(json.dumps({**_header(), "samples": [_sample(KEY)]}))
    capsule = tmp_path / "capsule"
    done = CliRunner().invoke(app, ["eval", "import-inspect", str(log), "--capsule", str(capsule)])
    assert done.exit_code == 0, done.output
    assert (capsule / "scores.jsonl").is_file()
    assert _files_containing(capsule, KEY) == []
    assert KEY not in done.output


def test_masked_sample_ids_stay_distinct_through_export(tmp_path: Path) -> None:
    capsule = tmp_path / "capsule"
    source = _archive(tmp_path / "log.eval", _header(), [_sample(KEY), _sample(OTHER_KEY)])
    import_eval_archive(source, capsule)
    ids = [s["id"] for s in json.loads((capsule / EVAL_LEDGER_PATH).read_text())["samples"]]
    assert len(set(ids)) == 2
    export_eval_archive(capsule, tmp_path / "out.eval")
    with zipfile.ZipFile(tmp_path / "out.eval") as zf:
        names = zf.namelist()
        scored = [json.loads(zf.read(n))["scores"] for n in names if n.startswith("samples/")]
    assert len(names) == len(set(names))
    assert not any(KEY in n or OTHER_KEY in n for n in names)
    assert len(scored) == 2 and all(scored)


def test_hex_sample_id_is_not_mistaken_for_a_secret(tmp_path: Path) -> None:
    capsule = tmp_path / "capsule"
    sample = {"id": HEX_ID, "epoch": 1, "scores": {"match": {"value": "C"}}}
    header = {"version": 2, "eval": {"task": "demo", "model": "mockllm/model"}}
    import_eval_archive(_archive(tmp_path / "log.eval", header, [sample]), capsule)
    ledger = json.loads((capsule / EVAL_LEDGER_PATH).read_text())
    assert [s["id"] for s in ledger["samples"]] == [HEX_ID]


@pytest.mark.parametrize(
    ("member", "data", "match"),
    [
        (f"samples/{KEY}_epoch_1.json", {"id": "q1", "epoch": 1}, "do not match"),
        (f"samples/{KEY}_epoch_1.json", [], "not a JSON object"),
        (f"../{KEY}.json", {}, "unsafe member name"),
    ],
)
def test_refusal_message_does_not_echo_the_secret(
    tmp_path: Path, member: str, data: Any, match: str
) -> None:
    path = tmp_path / "log.eval"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("header.json", json.dumps({"version": 2, "eval": {"task": "demo"}}))
        zf.writestr(member, json.dumps(data))
    with pytest.raises(InspectLogError, match=match) as caught:
        import_eval_archive(path, tmp_path / "capsule")
    assert KEY not in str(caught.value)


def test_content_refusal_keeps_its_type_and_hides_the_member_name(tmp_path: Path) -> None:
    header = {"version": 2, "eval": {"task": "demo", "model": "mockllm/model"}}
    source = _archive(tmp_path / "log.eval", header, [{"id": KEY, "epoch": 1, "x": KEY}])
    with pytest.raises(SecretsFoundError) as caught:
        import_eval_archive(source, tmp_path / "capsule", include_content=True)
    assert KEY not in str(caught.value)


def _two_masked_names() -> dict[str, Any]:
    scorers = (f"s-{KEY}", f"s-{OTHER_KEY}")
    return {
        "version": 2,
        "eval": {
            "task": "demo",
            "model": "mockllm/model",
            "revision": {KEY: "first", OTHER_KEY: "second"},
        },
        "results": {
            "scores": [
                {"scorer": name, "metrics": {"mean": {"value": value}}}
                for name, value in zip(scorers, (0.25, 0.75))
            ]
            + [{"scorer": "m", "metrics": {KEY: {"value": 0.1}, OTHER_KEY: {"value": 0.2}}}]
        },
        "samples": [
            {
                "id": "q1",
                "epoch": 1,
                "scores": {scorers[0]: {"value": 0.25}, scorers[1]: {"value": 0.75}},
            }
        ],
    }


def test_keys_that_mask_to_the_same_string_are_both_kept() -> None:
    result = import_inspect_data(_two_masked_names(), "log.json")
    assert sorted(result.unmapped["eval.revision"].values()) == ["first", "second"]


def test_names_that_mask_to_the_same_string_stay_distinct() -> None:
    result = import_inspect_data(_two_masked_names(), "log.json")
    span = {s.name: s for s in result.scores if s.subject_kind == "span"}
    assert sorted(s.value for s in span.values()) == [0.25, 0.75]
    assert len({s.evaluator_id for s in span.values()}) == 2
    totals = {s.name: s.value for s in result.scores if s.subject_kind == "capsule"}
    assert len(totals) == 4
    assert {name: totals[f"{name}/mean"] for name in span} == {
        name: score.value for name, score in span.items()
    }
    assert KEY not in result.model_dump_json() and OTHER_KEY not in result.model_dump_json()


def test_both_colliding_scorers_survive_the_eval_round_trip(tmp_path: Path) -> None:
    data = _two_masked_names()
    samples = data.pop("samples")
    capsule = tmp_path / "capsule"
    import_eval_archive(_archive(tmp_path / "log.eval", data, samples), capsule)
    export_eval_archive(capsule, tmp_path / "out.eval")
    with zipfile.ZipFile(tmp_path / "out.eval") as zf:
        member = next(n for n in zf.namelist() if n.startswith("samples/"))
        exported = json.loads(zf.read(member))
    assert sorted(s["value"] for s in exported["scores"].values()) == [0.25, 0.75]

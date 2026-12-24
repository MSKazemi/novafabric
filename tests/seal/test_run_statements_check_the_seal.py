"""``nova lineage emit-openlineage`` and ``nova energy attest`` put out statements about a run, so
they refuse a capsule whose seal was removed or does not verify, and do not read a file added
after sealing, as every export does."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import Result

from .test_unusable_seal_config import (  # noqa: F401 — host is a fixture
    Host,
    _misspell,
    _never_sealed,
    _nova,
    host,
)

Run = Callable[[Path, Path], Result]

COMMANDS: dict[str, Run] = {
    "emit-openlineage": lambda capsule, out: _nova(
        "lineage", "emit-openlineage", str(capsule), "--output", str(out)
    ),
    "energy attest": lambda capsule, out: _nova(
        "energy", "attest", str(capsule), "--rapl-base", str(out.parent / "none"), "-o", str(out)
    ),
}


@pytest.fixture(params=COMMANDS)
def run(request: pytest.FixtureRequest) -> Run:
    return COMMANDS[request.param]


def _refused(done: Result, out: Path, reason: str) -> None:
    assert done.exit_code == 2, done.output
    assert reason in done.stderr
    assert not out.exists()


def test_a_sound_or_never_sealed_capsule_is_taken(
    host: Host, run: Run, tmp_path: Path  # noqa: F811
) -> None:
    for capsule in (host.signed, _never_sealed(host)):
        done = run(capsule, tmp_path / f"{capsule.name}.jsonl")
        assert done.exit_code == 0, done.output
        assert (tmp_path / f"{capsule.name}.jsonl").exists()


def test_a_removed_seal_is_refused(host: Host, run: Run, tmp_path: Path) -> None:  # noqa: F811
    _refused(run(host.stripped, tmp_path / "o"), tmp_path / "o", "seal_removed")


def test_an_edited_capsule_is_refused(host: Host, run: Run, tmp_path: Path) -> None:  # noqa: F811
    with (host.signed / "capsule.yaml").open("a") as manifest:
        manifest.write("edited: true\n")
    _refused(run(host.signed, tmp_path / "o"), tmp_path / "o", "evidence_modified")


def test_an_unusable_config_is_refused(host: Host, run: Run, tmp_path: Path) -> None:  # noqa: F811
    never = _never_sealed(host)
    _misspell(host)
    _refused(run(never, tmp_path / "o"), tmp_path / "o", "seal_config_unusable")


def test_a_signed_manifest_that_cannot_be_read_is_refused(
    host: Host, run: Run, tmp_path: Path  # noqa: F811
) -> None:
    (host.signed / ".seal" / "manifest.dsse").write_text("not an envelope")
    done = run(host.signed, tmp_path / "o")
    assert done.exit_code == (1 if run is COMMANDS["emit-openlineage"] else 2), done.output
    assert "nova verify" in done.stderr
    assert not (tmp_path / "o").exists()


def test_a_refusal_is_said_once(host: Host, run: Run, tmp_path: Path) -> None:  # noqa: F811
    done = run(host.stripped, tmp_path / "o")
    assert "Finding:" not in done.stderr and done.stderr.count("seal_removed") == 1


def test_energy_attest_leaves_the_capsule_as_it_was(host: Host) -> None:  # noqa: F811
    done = _nova("energy", "attest", str(host.stripped))
    assert done.exit_code == 2 and "seal_removed" in done.stderr
    assert not (host.stripped / "energy-receipts.jsonl").exists()


def test_a_folder_with_one_removed_seal_emits_nothing(
    host: Host, tmp_path: Path  # noqa: F811
) -> None:
    """Every capsule is checked before the first is sent, as for a damaged one."""
    out = tmp_path / "events.ndjson"
    _never_sealed(host)
    done = COMMANDS["emit-openlineage"](host.stripped.parent, out)
    _refused(done, out, "seal_removed")
    assert host.stripped.name in done.stderr and "delivered" not in done.output


#: command -> the file it reads and a record that would show up in what it puts out
ADDED = {
    "emit-openlineage": (
        "lineage.jsonl",
        {"edge_type": "consumed", "target": {"kind": "asset", "asset_ref": "planted@1"}},
    ),
    "energy attest": ("energy-samples.jsonl", {"ts": 1, "domains_uj": {"planted": "not a number"}}),
}
NOT_EXPORTED = "not exported, not covered by the seal (1): "


def _plant(capsule: Path, command: str) -> str:
    name, record = ADDED[command]
    (capsule / name).write_text(json.dumps(record) + "\n")
    return name


def _records(out: Path) -> list[dict[str, object]]:
    """What was put out, without the ids and times of this very call."""
    fresh = ("receipt_id", "generated_at", "payload_hash")
    records = [json.loads(line) for line in out.read_text().splitlines()]
    assert records
    return [{k: v for k, v in record.items() if k not in fresh} for record in records]


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("linked", [False, True], ids=["directory", "link"])
def test_a_file_added_after_sealing_is_not_read(
    host: Host, tmp_path: Path, command: str, linked: bool  # noqa: F811
) -> None:
    given = host.signed
    if linked:
        given = tmp_path / "latest"
        given.symlink_to(host.signed)
    before = COMMANDS[command](host.signed, tmp_path / "before")
    assert before.exit_code == 0, before.output
    name = _plant(host.signed, command)

    done = COMMANDS[command](given, tmp_path / "after")

    assert done.exit_code == 0, done.output
    assert done.stderr.count(NOT_EXPORTED + name) == 1
    assert "planted" not in (tmp_path / "after").read_text()
    assert _records(tmp_path / "after") == _records(tmp_path / "before")
    assert (host.signed / name).is_file()


@pytest.mark.parametrize("command", COMMANDS)
def test_an_unsealed_capsule_is_read_whole(
    host: Host, tmp_path: Path, command: str  # noqa: F811
) -> None:
    never = _never_sealed(host)
    _plant(never, command)
    done = COMMANDS[command](never, tmp_path / "o")
    assert "not exported" not in done.stderr
    if command == "energy attest":
        assert done.exit_code == 2 and "energy-samples.jsonl" in done.stderr
    else:
        assert done.exit_code == 0 and "planted" in (tmp_path / "o").read_text()


def test_the_facets_do_not_read_an_added_result(
    host: Host, tmp_path: Path  # noqa: F811
) -> None:
    def facets(out: Path) -> dict[str, dict[str, str]]:
        done = _nova(
            "lineage", "emit-openlineage", str(host.signed), "--with-facets", "--output", str(out)
        )
        assert done.exit_code == 0, done.output
        return json.loads(out.read_text().splitlines()[-1])["run"]["facets"]  # type: ignore[no-any-return]

    before = facets(tmp_path / "before")
    (host.signed / "eval_result.json").write_text('{"passed": true, "suite_id": "planted"}')
    after = facets(tmp_path / "after")
    assert after["novafabric_eval"]["verdict"] == "n/a"
    assert after == before  # the capsule hash too, and the capsule's own name


def test_job_receipts_added_after_sealing_are_not_carried_over(
    host: Host, tmp_path: Path  # noqa: F811
) -> None:
    from novafabric.runners._slurm_energy import capture_slurm_energy

    sacct = "JobID|ConsumedEnergyRaw|ElapsedRaw\n7|5000|10\n"
    never = _never_sealed(host)
    for capsule in (never, host.signed):
        receipt = capture_slurm_energy(
            capsule_dir=capsule, job_id="7", sacct_output=sacct, run_id="r", node_id="n",
            energy_counter_available=True,
        )  # fmt: skip
        assert receipt is not None
    assert COMMANDS["energy attest"](never, tmp_path / "never").exit_code == 0
    done = COMMANDS["energy attest"](host.signed, tmp_path / "sealed")
    assert done.exit_code == 0, done.output
    assert "sacct_energy" in (tmp_path / "never").read_text()
    assert "sacct_energy" not in (tmp_path / "sealed").read_text()
    assert NOT_EXPORTED + "energy-receipts.jsonl" in done.stderr


@pytest.mark.parametrize("export", [("lineage", "export-prov"), ("export", "--html")], ids=" ".join)
def test_an_export_through_a_link_leaves_an_added_file_out_too(
    host: Host, tmp_path: Path, export: tuple[str, ...]  # noqa: F811
) -> None:
    """It named the file as not exported, and exported it."""
    edge = {
        "edge_type": "consumed",
        "source": {"kind": "run", "run_id": "r"},
        "target": {"kind": "asset", "asset_ref": "planted@1"},
    }
    (host.signed / "lineage.jsonl").write_text(json.dumps(edge) + "\n")
    (host.signed / "scores.jsonl").write_text('{"name": "planted", "value": 1}\n')
    link = tmp_path / "latest"
    link.symlink_to(host.signed)

    done = _nova(*export, str(link), "--output", str(tmp_path / "o"))

    assert done.exit_code == 0, done.output
    assert "not exported" in done.stderr
    assert "planted" not in (tmp_path / "o").read_text()

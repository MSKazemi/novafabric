"""Under a legal hold or WORM lock a command may add to a capsule, never replace what is there.

A comment or a score is added. A default export, the receipts, a dataset facet, the ledger
and the tool calls are kept as they are once they exist.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from science.conftest import RUN_ID as SCIENCE_RUN_ID
from science.conftest import make_capsule as make_science_capsule
from typer.testing import CliRunner

from novafabric.audit import AuditLog, resolve_audit_log_path
from novafabric.cli.main import app

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "capsules" / "minimal-run"
FACET = "extensions/dev.novafabric.dataset-provenance/ds.json"
OLD = b'{"recorded": "earlier"}\n'

#: The command (the capsule replaces ``@``), the file it replaces, its refusal exit code.
DEFAULT_OUTPUTS = [
    pytest.param(["export-c2pa", "@"], "c2pa-manifest.json", id="c2pa"),
    pytest.param(["export-aibom", "@"], "aibom.json", id="export-aibom"),
    pytest.param(["aibom", "generate", "@", "--force"], "aibom.json", id="aibom-generate"),
    pytest.param(["export-hipaa-proof", "@"], "hipaa-proof.json", id="hipaa"),
    pytest.param(
        ["export-system-card", "@", "--key", "k.pem"], "system-card.intoto.json", id="system-card"
    ),
    pytest.param(["lineage", "export-prov", "@"], "prov.json", id="prov-json"),
    pytest.param(
        ["lineage", "export-prov", "@", "--format", "prov-n"], "prov.provn", id="prov-n"
    ),
    pytest.param(["energy", "attest", "@"], "energy-receipts.jsonl", id="energy"),
]


@pytest.fixture
def capsule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "nf"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.chdir(tmp_path)
    key = Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    (tmp_path / "k.pem").write_bytes(key)
    log = {
        "version": 2,
        "status": "success",
        "eval": {"task": "t", "model": "m", "dataset": {"name": "ds"}},
        "results": {"total_samples": 1, "completed_samples": 1, "scores": []},
        "samples": [{"id": 1, "epoch": 1, "scores": {"acc": {"value": "C"}}}],
    }
    (tmp_path / "log.json").write_text(json.dumps(log))
    path = home / "capsules" / "run-1"
    shutil.copytree(EXAMPLE, path)
    return path


def _run(capsule: Path, *args: str) -> tuple[int, str]:
    result = CliRunner().invoke(app, [str(capsule) if a == "@" else a for a in args])
    text = result.output.replace("│", " ")
    return result.exit_code, " ".join(text.split())


def _registry(capsule: Path) -> Path:
    registry = capsule.parents[1] / "registries" / "other"
    registry.mkdir(parents=True, exist_ok=True)
    return registry


def _hold(capsule: Path) -> None:
    from novafabric.retention.holds import place_hold

    place_hold("other", "case 1", actor="t")


def _damaged_ledger(capsule: Path) -> None:
    (_registry(capsule) / "holds.jsonl").write_text("{broken\n")


def _worm_lock(capsule: Path) -> None:
    from novafabric.storage._local_worm import LocalWormAdapter

    LocalWormAdapter(_registry(capsule) / "worm.db").put(capsule.name, b"x", retention_days=30)


def _damaged_worm(capsule: Path) -> None:
    (_registry(capsule) / "worm.db").write_bytes(b"not a database, whatever its name says")


Limit = Callable[[Path], None]

#: What keeps a capsule as it is, and what a refusal calls it.
LIMITS: dict[Limit, str] = {
    _hold: "legal hold",
    _damaged_ledger: "legal hold",
    _worm_lock: "WORM",
    _damaged_worm: "WORM database",
}


def _snapshot(capsule: Path) -> dict[str, bytes]:
    return {str(p.relative_to(capsule)): p.read_bytes() for p in capsule.rglob("*") if p.is_file()}


def _rewrites() -> list[dict[str, object]]:
    log = resolve_audit_log_path()
    if not log.exists():
        return []
    return [e.details for e in AuditLog(log).query() if e.event_type.value == "capsule.rewrite"]


def _tool_call(capsule: Path) -> None:
    """One recorded call with a schema and no verdict, which ``--write`` would add."""
    (capsule / "schemas").mkdir(exist_ok=True)
    (capsule / "schemas" / "a.json").write_text(json.dumps({"type": "object"}))
    call = {
        "tool_call_id": "c1", "tool_name": "t", "arguments": {}, "result": {},
        "arguments_schema_ref": "schemas/a.json",
    }  # fmt: skip
    (capsule / "tool-calls.jsonl").write_text(json.dumps(call) + "\n")


# --- default outputs -----------------------------------------------------------------------


@pytest.mark.parametrize("limit", LIMITS)
@pytest.mark.parametrize(("args", "name"), DEFAULT_OUTPUTS)
def test_a_default_output_does_not_replace_a_file_of_a_held_capsule(
    capsule: Path, args: list[str], name: str, limit: Limit
) -> None:
    (capsule / name).write_bytes(OLD)
    before = _snapshot(capsule)
    limit(capsule)
    code, output = _run(capsule, *args)
    assert code == 2, output
    assert LIMITS[limit] in output and "Nothing was written" in output
    assert _snapshot(capsule) == before


@pytest.mark.parametrize("limit", LIMITS)
@pytest.mark.parametrize(("args", "name"), DEFAULT_OUTPUTS)
def test_a_default_output_is_added_to_a_held_capsule(
    capsule: Path, args: list[str], name: str, limit: Limit
) -> None:
    before = _snapshot(capsule)
    limit(capsule)
    code, output = _run(capsule, *args)
    assert code == 0, output
    after = _snapshot(capsule)
    assert name in after and name not in before
    assert {k: v for k, v in after.items() if k in before} == before


@pytest.mark.parametrize(("args", "name"), DEFAULT_OUTPUTS)
def test_without_a_hold_a_default_output_is_replaced(
    capsule: Path, args: list[str], name: str
) -> None:
    old = b"" if name == "energy-receipts.jsonl" else OLD  # that file is read first
    _tool_call(capsule)  # an action to give a receipt to
    (capsule / name).write_bytes(old)
    code, output = _run(capsule, *args)
    assert code == 0, output
    assert (capsule / name).read_bytes() != old


def test_a_named_output_does_not_replace_a_file_of_a_held_capsule(
    capsule: Path, tmp_path: Path
) -> None:
    before = _snapshot(capsule)
    (tmp_path / "link.json").symlink_to(capsule / "trace.jsonl")
    _hold(capsule)
    for target in (capsule / "trace.jsonl", tmp_path / "link.json"):
        code, output = _run(capsule, "export-aibom", "@", "--output", str(target))
        assert code == 2, output
        assert "legal hold" in output
    assert _snapshot(capsule) == before


def test_a_named_output_elsewhere_is_replaced_under_a_hold(capsule: Path, tmp_path: Path) -> None:
    out = tmp_path / "bom.json"
    out.write_bytes(OLD)
    (capsule / "aibom.json").write_bytes(OLD)
    _hold(capsule)
    code, output = _run(capsule, "export-aibom", "@", "--output", str(out))
    assert code == 0, output
    assert out.read_bytes() != OLD
    assert (capsule / "aibom.json").read_bytes() == OLD


def test_a_hold_beside_a_linked_store_counts(
    capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (capsule / "aibom.json").write_bytes(OLD)
    link = tmp_path / "elsewhere" / "store"
    link.parent.mkdir()
    link.symlink_to(capsule.parent)
    ledger = link.parent / "registries" / "old" / "holds.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text("{broken\n")
    for args in (
        ["export-c2pa", str(link / "run-1"), "--output", str(link / "run-1" / "aibom.json")],
        ["aibom", "generate", str(link / "run-1"), "--force"],
    ):
        code, output = _run(capsule, *args)
        assert code == 2, output
    batch = ["aibom", "generate", "--all", "--force", "--capsules-dir", str(link)]
    code, output = _run(capsule, *batch)
    assert code == 1, output
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(link))
    code, output = _run(capsule, "export-aibom", "@")
    assert code == 2, output
    assert (capsule / "aibom.json").read_bytes() == OLD


def test_a_batch_says_which_capsule_is_held_and_writes_the_missing_ones(capsule: Path) -> None:
    other = capsule.parent / "run-2"
    shutil.copytree(capsule, other)
    (capsule / "aibom.json").write_bytes(OLD)
    _hold(capsule)
    code, output = _run(capsule, "aibom", "generate", "--all", "--force")
    assert code == 1, output
    assert "run-1" in output and "legal hold" in output
    assert "1 written" in output and "0 sealed" in output and "1 failed" in output
    assert (capsule / "aibom.json").read_bytes() == OLD
    assert (other / "aibom.json").is_file()


# --- a file the command names itself -------------------------------------------------------

Writer = Callable[[Path], tuple[list[str], str]]


def _card(capsule: Path) -> tuple[list[str], str]:
    card = str(capsule / "card.json")
    new = ["eval", "card", "new", "--card-id", "c", "--name", "n", "--source", "human"]
    code, output = _run(capsule, *new, "--out", card)
    assert code == 0, output
    return ["eval", "card", "sign", card], "card.json"


def _incident(capsule: Path) -> tuple[list[str], str]:
    code, output = _run(
        capsule, "incident", "open", "--title", "t", "--classification", "other",
        "--severity", "high", "--occurred-at", "2026-12-01T00:00:00+00:00",
    )  # fmt: skip
    assert code == 0, output
    number = output.split("Opened incident ")[1].split()[0]
    return ["incident", "export", number, "--format", "dora"], f"incident-{number}-dora.json"


def _pricing(capsule: Path) -> tuple[list[str], str]:
    args = ["pricing", "add", "m", "--catalog", str(capsule / "pricing.yaml"), "--input"]
    code, output = _run(capsule, *args, "1")
    assert code == 0, output
    return [*args, "2"], "pricing.yaml"


def _project_pricing(capsule: Path) -> tuple[list[str], str]:
    args = ["pricing", "add", "m", "--input"]
    code, output = _run(capsule, *args, "1")
    assert code == 0, output
    return [*args, "2"], ".novafabric/pricing.yaml"


def _slsa(capsule: Path) -> tuple[list[str], str]:
    spec = Path(__file__).resolve().parents[1] / "fixtures" / "valid_model.yaml"
    code, output = _run(capsule, "register", str(spec))
    assert code == 0, output
    asset = "fraud-model@1.0.0"
    args = ["promote", "direct", asset, "--to", "staging", "--slsa-provenance"]
    return [*args, "--identity", "tester"], "fraud-model-1.0.0.slsa.json"


CHOSEN = [_card, _incident, _pricing, _project_pricing, _slsa]


@pytest.fixture
def inside(capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The capsule, with the command run from inside it."""
    monkeypatch.setenv("HOME", str(tmp_path))  # the keyring
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(tmp_path / "reg.db"))
    monkeypatch.chdir(capsule)
    return capsule


@pytest.mark.parametrize("writer", CHOSEN)
def test_a_file_the_command_names_itself_is_not_replaced_under_a_hold(
    inside: Path, writer: Writer
) -> None:
    args, name = writer(inside)
    if not (inside / name).exists():
        (inside / name).write_bytes(OLD)
    before = _snapshot(inside)
    _hold(inside)
    code, output = _run(inside, *args)
    assert code == 2, output
    assert "legal hold" in output and "Nothing was written" in output
    assert _snapshot(inside) == before


@pytest.mark.parametrize("writer", CHOSEN)
def test_a_file_the_command_names_itself_is_replaced_without_a_hold(
    inside: Path, writer: Writer
) -> None:
    args, name = writer(inside)
    if not (inside / name).exists():
        (inside / name).write_bytes(OLD)
    old = (inside / name).read_bytes()
    code, output = _run(inside, *args)
    assert code == 0, output
    assert (inside / name).read_bytes() != old


def test_a_refused_provenance_file_leaves_the_asset_where_it_was(inside: Path) -> None:
    from novafabric.registry.service import get_asset

    args, name = _slsa(inside)
    (inside / name).write_bytes(OLD)
    before = get_asset("fraud-model", "1.0.0")
    _hold(inside)
    code, output = _run(inside, *args)
    assert code == 2, output
    assert before is not None and get_asset("fraud-model", "1.0.0") == before


@pytest.mark.parametrize("name", ["b.zip.dsse.json", "b.zip.mldsa.json"])
def test_a_file_beside_the_bundle_is_not_replaced_under_a_hold(capsule: Path, name: str) -> None:
    (capsule / name).write_bytes(OLD)
    before = _snapshot(capsule)
    _hold(capsule)
    option = ["--dsse"] if "dsse" in name else ["--pq-key", "k.pem"]
    bundle = str(capsule / "b.zip")
    code, output = _run(
        capsule, "export-evidence", "@", "--key", "k.pem", "--output", bundle, *option
    )
    assert code == 2, output
    assert "legal hold" in output and name in output
    assert _snapshot(capsule) == before


@pytest.fixture
def subject_index(capsule: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """What `nova subject-proof` needs: a pepper and an index, here an empty one."""
    from novafabric.compliance.pii.index import RedactionSubjectIndex

    monkeypatch.setenv("NOVA_PII_PEPPER", "made-up")
    index = capsule.parents[1] / "compliance" / "redaction_subject_idx.db"
    index.parent.mkdir(parents=True)
    with RedactionSubjectIndex(db_path=index):
        pass


def test_the_seal_beside_a_subject_proof_is_kept_under_a_hold(
    capsule: Path, subject_index: None
) -> None:
    """A new report removed the seal of the earlier one, or replaced it with its own."""
    (capsule / "proof.seal.json").write_bytes(OLD)
    before = _snapshot(capsule)
    _hold(capsule)
    args = ["subject-proof", "someone@example.com", "--output"]
    code, output = _run(capsule, *args, str(capsule / "proof.txt"))
    assert code == 2, output
    assert "legal hold" in output and "proof.seal.json" in output
    assert _snapshot(capsule) == before
    code, output = _run(capsule, *args, str(capsule / "other.txt"))
    assert code == 0, output
    after = _snapshot(capsule)
    assert "other.txt" in after and {k: v for k, v in after.items() if k in before} == before


@pytest.mark.parametrize("target", ["elsewhere.json", "missing.json"])
@pytest.mark.parametrize(
    ("args", "name"),
    [
        (["subject-proof", "someone@example.com", "--output", "@/p.json"], "p.seal.json"),
        (
            ["export-evidence", "@", "--key", "k.pem", "--pq-key", "k.pem", "--output", "@/b.zip"],
            "b.zip.mldsa.json",
        ),
    ],
)
def test_a_link_beside_an_output_is_kept_under_a_hold(
    capsule: Path, subject_index: None, args: list[str], name: str, target: str
) -> None:
    """The file is replaced by a rename, so a link in the capsule went, wherever it led."""
    (capsule.parents[2] / "elsewhere.json").write_bytes(OLD)
    link = capsule / name
    link.symlink_to(capsule.parents[2] / target)
    before = _snapshot(capsule)
    _hold(capsule)
    code, output = _run(capsule, *(a.replace("@/", f"{capsule}/") for a in args))
    assert code == 2, output
    assert "legal hold" in output and name in output
    assert link.is_symlink() and _snapshot(capsule) == before


@pytest.mark.parametrize("output", [".", "..", "/"])
def test_a_subject_proof_into_a_directory_is_a_one_line_error(
    capsule: Path, subject_index: None, output: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """A path without a file name has no seal beside it to look at."""
    with pytest.raises(SystemExit) as stopped:
        app(["subject-proof", "someone@example.com", "--output", output])
    assert stopped.value.code == 2
    assert capsys.readouterr().err.startswith("error: Is a directory")


def test_a_linked_seal_outside_a_held_capsule_is_replaced(
    capsule: Path, subject_index: None, tmp_path: Path
) -> None:
    (tmp_path / "elsewhere.json").write_bytes(OLD)
    (tmp_path / "p.seal.json").symlink_to(tmp_path / "elsewhere.json")
    _hold(capsule)
    code, output = _run(
        capsule, "subject-proof", "someone@example.com", "--output", str(tmp_path / "p.json")
    )
    assert code == 0, output
    assert not (tmp_path / "p.seal.json").is_symlink()
    assert (tmp_path / "elsewhere.json").read_bytes() == OLD


def test_a_file_beside_the_bundle_that_is_not_written_refuses_nothing(capsule: Path) -> None:
    (capsule / "b.zip.dsse.json").write_bytes(OLD)
    _hold(capsule)
    bundle = capsule / "b.zip"
    code, output = _run(
        capsule, "export-evidence", "@", "--key", "k.pem", "--output", str(bundle)
    )
    assert code == 0, output
    assert bundle.is_file() and (capsule / "b.zip.dsse.json").read_bytes() == OLD


# --- imported scores and comments ----------------------------------------------------------


@pytest.mark.parametrize("limit", LIMITS)
def test_an_import_does_not_replace_a_dataset_facet_of_a_held_capsule(
    capsule: Path, limit: Limit
) -> None:
    (capsule / FACET).parent.mkdir(parents=True)
    (capsule / FACET).write_bytes(OLD)
    before = _snapshot(capsule)
    limit(capsule)
    code, output = _run(capsule, "eval", "import-inspect", "log.json", "--capsule", "@")
    assert code == 2, output
    assert LIMITS[limit] in output and "Nothing was written" in output
    assert _snapshot(capsule) == before


@pytest.mark.parametrize("limit", LIMITS)
def test_comments_and_imported_scores_are_added_under_a_hold(
    capsule: Path, limit: Limit
) -> None:
    before = _snapshot(capsule)
    limit(capsule)
    for args in (
        ["eval", "import-inspect", "log.json", "--capsule", "@"],
        ["comment", "add", "--subject", "@", "--body", "one"],
        ["comment", "add", "--subject", "@", "--body", "two"],
    ):
        code, output = _run(capsule, *args)
        assert code == 0, output
    after = _snapshot(capsule)
    assert {k: v for k, v in after.items() if k in before} == before
    assert FACET in after and after["comments.jsonl"].count(b"\n") == 2


# --- the ledger ----------------------------------------------------------------------------


@pytest.mark.parametrize("limit", LIMITS)
def test_the_first_anchor_is_added_and_the_next_one_refused(capsule: Path, limit: Limit) -> None:
    limit(capsule)
    code, output = _run(capsule, "ledger", "anchor", "@", "--key", "k.pem")
    assert code == 0, output
    code, output = _run(capsule, "comment", "add", "--subject", "@", "--body", "one")
    assert code == 0, output
    before = _snapshot(capsule)
    code, output = _run(capsule, "ledger", "anchor", "@", "--key", "k.pem")
    assert code == 1, output
    assert LIMITS[limit] in output and "Nothing was written" in output
    assert _snapshot(capsule) == before


def test_without_a_hold_a_capsule_is_anchored_again(capsule: Path) -> None:
    for _ in range(2):
        code, output = _run(capsule, "ledger", "anchor", "@", "--key", "k.pem")
        assert code == 0, output


def test_an_attested_replay_is_refused_before_it_runs(capsule: Path, tmp_path: Path) -> None:
    code, output = _run(capsule, "ledger", "anchor", "@", "--key", "k.pem")
    assert code == 0, output
    before = _snapshot(capsule)
    _hold(capsule)
    code, output = _run(
        capsule, "evidence", "attest-replay", "@", "--key", "k.pem", "--mode", "forensic",
        "--anchor", "--output", str(tmp_path / "att.json"), "--output-dir", str(tmp_path / "rep"),
    )  # fmt: skip
    assert code == 1, output
    assert "legal hold" in output
    assert _snapshot(capsule) == before
    assert not (tmp_path / "att.json").exists() and not (tmp_path / "rep").exists()


# --- the tool calls ------------------------------------------------------------------------


@pytest.mark.parametrize("limit", LIMITS)
def test_verdicts_are_not_written_into_a_held_capsule(capsule: Path, limit: Limit) -> None:
    _tool_call(capsule)
    before = _snapshot(capsule)
    limit(capsule)
    code, output = _run(capsule, "validate", "@", "--schemas", "--write")
    assert code == 1, output
    assert "--write refused" in output and "Nothing was changed" in output
    assert _snapshot(capsule) == before
    assert _rewrites() == []
    code, output = _run(capsule, "validate", "@", "--schemas")
    assert code == 0, output


def test_verdicts_that_change_nothing_are_not_refused(capsule: Path) -> None:
    (capsule / "tool-calls.jsonl").write_text('{"tool_call_id": "c1", "tool_name": "t"}\n')
    before = _snapshot(capsule)
    _hold(capsule)
    code, output = _run(capsule, "validate", "@", "--schemas", "--write")
    assert code == 0, output
    assert _snapshot(capsule) == before


def test_written_verdicts_leave_one_audit_entry(capsule: Path) -> None:
    import hashlib

    _tool_call(capsule)
    old = (capsule / "tool-calls.jsonl").read_bytes()
    code, output = _run(capsule, "validate", "@", "--schemas", "--write")
    assert code == 0, output
    assert (capsule / "tool-calls.jsonl").read_bytes() != old
    [entry] = _rewrites()
    assert entry["command"] == "nova validate --schemas --write"
    assert entry["completed"] is True
    assert entry["records_annotated"] == 1
    assert entry["replaced_tool_calls_sha256"] == hashlib.sha256(old).hexdigest()


def test_verdicts_are_not_written_when_the_audit_log_cannot_take_the_entry(
    capsule: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _tool_call(capsule)
    before = _snapshot(capsule)
    (tmp_path / "log-dir").mkdir()
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "log-dir"))
    code, output = _run(capsule, "validate", "@", "--schemas", "--write")
    assert code == 1, output
    assert "audit log" in output and "--write refused" in output
    assert _snapshot(capsule) == before


def test_a_failure_of_the_log_after_the_change_prints_the_record(
    capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tool_call(capsule)

    def broken(*_: object, **__: object) -> None:
        raise OSError("disk gone")

    monkeypatch.setattr(AuditLog, "append", broken)
    code, output = _run(capsule, "validate", "@", "--schemas", "--write")
    assert code == 1, output
    assert "Keep this record" in output


# --- a link at an output, or on the way to it ----------------------------------------------

#: A command that ends in ``--output`` and reads ``SOURCE``, and the name it is given there.
LINKED_OUTPUTS = [
    pytest.param(
        ["export-evidence", "SOURCE", "--key", "KEY", "--output"], "b.zip", id="evidence"
    ),
    pytest.param(["export-aibom", "SOURCE", "--output"], "bom.json", id="aibom"),
    pytest.param(["export-rocrate", "SOURCE", "--output"], "run.crate.zip", id="rocrate"),
    pytest.param(["eval", "export-inspect", "SOURCE", "--output"], "log.json", id="inspect-json"),
    pytest.param(["eval", "export-inspect", "SOURCE", "--output"], "log.eval", id="inspect-eval"),
]


def _from_another(capsule: Path, args: list[str]) -> list[str]:
    """*args* reading a second capsule: an export refuses a link in the one it reads."""
    source = capsule.parents[2] / "other"
    shutil.copytree(capsule, source)
    names = {"SOURCE": str(source), "KEY": str(capsule.parents[2] / "k.pem")}
    return [names.get(a, a) for a in args]


@pytest.mark.parametrize("target", ["elsewhere", "missing"])
@pytest.mark.parametrize(("args", "name"), LINKED_OUTPUTS)
def test_an_output_that_is_a_link_of_a_held_capsule_is_refused(
    capsule: Path, tmp_path: Path, args: list[str], name: str, target: str
) -> None:
    args = _from_another(capsule, args)
    (tmp_path / "elsewhere").write_bytes(OLD)
    link = capsule / name
    link.symlink_to(tmp_path / target)
    before = _snapshot(capsule)
    _hold(capsule)
    code, output = _run(capsule, *args, str(link))
    assert code == 2, output
    assert "legal hold" in output and "Nothing was written" in output
    assert link.is_symlink() and link.readlink() == tmp_path / target
    assert _snapshot(capsule) == before
    assert (tmp_path / "elsewhere").read_bytes() == OLD and not (tmp_path / "missing").exists()


@pytest.mark.parametrize(("args", "name"), LINKED_OUTPUTS)
def test_an_output_reached_through_a_link_of_a_held_capsule_is_refused(
    capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str], name: str
) -> None:
    """A linked directory, a relative path, and a link elsewhere that leads through one."""
    args = _from_another(capsule, args)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / name).write_bytes(OLD)
    (capsule / "dir").symlink_to(outside)
    (capsule / "file").symlink_to(outside / name)
    (tmp_path / f"alias-{name}").symlink_to(capsule / "file")
    _hold(capsule)
    monkeypatch.chdir(capsule)
    for target in (
        capsule / "dir" / f"new-{name}",
        capsule / "dir" / name,
        Path("dir") / name,
        tmp_path / f"alias-{name}",
    ):
        code, output = _run(capsule, *args, str(target))
        assert code == 2, f"{target}: {output}"
        assert "legal hold" in output
    assert [p.name for p in outside.iterdir()] == [name]
    assert (outside / name).read_bytes() == OLD


@pytest.mark.parametrize(("args", "name"), LINKED_OUTPUTS)
def test_a_link_of_a_capsule_that_is_not_held_is_no_refusal(
    capsule: Path, tmp_path: Path, args: list[str], name: str
) -> None:
    args = _from_another(capsule, args)
    (capsule / name).symlink_to(tmp_path / "new")
    code, output = _run(capsule, *args, str(capsule / name))
    assert "legal hold" not in output, (code, output)


@pytest.mark.parametrize(("args", "name"), LINKED_OUTPUTS)
def test_a_link_outside_a_held_capsule_is_no_refusal(
    capsule: Path, tmp_path: Path, args: list[str], name: str
) -> None:
    args = _from_another(capsule, args)
    (tmp_path / "there").mkdir()
    (tmp_path / "way").symlink_to(tmp_path / "there")
    _hold(capsule)
    code, output = _run(capsule, *args, str(tmp_path / "way" / name))
    assert code == 0, output
    assert (tmp_path / "there" / name).is_file()


@pytest.mark.parametrize("there", ["file", "elsewhere", "missing"])
@pytest.mark.parametrize("suffix", [".science.rocrate.zip", ".fair-binding.json"])
def test_the_science_crate_replaces_nothing_in_a_held_capsule(
    capsule: Path, tmp_path: Path, suffix: str, there: str
) -> None:
    """``--out`` names the directory; the command chooses the two names in it.

    A file there is kept by the hold. A link there is refused before that, held or not.
    """
    source = make_science_capsule(tmp_path / "science")
    (tmp_path / "elsewhere").write_bytes(OLD)
    name = capsule / f"{SCIENCE_RUN_ID}{suffix}"
    if there == "file":
        name.write_bytes(OLD)
    else:
        name.symlink_to(tmp_path / there)
    before = _snapshot(capsule)
    _hold(capsule)
    args = ["export-rocrate-science", "--capsule", str(source), "--out", str(capsule)]
    code, output = _run(capsule, *args)
    expected = (2, "legal hold") if there == "file" else (1, "names a symbolic link")
    assert code == expected[0] and expected[1] in output, (code, output)
    assert name.is_symlink() == (there != "file")
    assert _snapshot(capsule) == before  # the other of the two files was not written either
    assert (tmp_path / "elsewhere").read_bytes() == OLD and not (tmp_path / "missing").exists()


def test_the_science_crate_is_not_written_through_a_link_of_a_held_capsule(
    capsule: Path, tmp_path: Path
) -> None:
    source = make_science_capsule(tmp_path / "science")
    outside = tmp_path / "outside"
    outside.mkdir()
    (capsule / "dir").symlink_to(outside)
    _hold(capsule)
    args = ["export-rocrate-science", "--capsule", str(source), "--out", str(capsule / "dir")]
    code, output = _run(capsule, *args)
    assert code == 2, output
    assert "legal hold" in output
    assert list(outside.iterdir()) == []


def test_a_relative_output_without_a_working_directory_is_no_traceback(
    capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.capsule._held import output_blocked

    gone = tmp_path / "gone"
    gone.mkdir()
    monkeypatch.chdir(gone)
    gone.rmdir()
    assert output_blocked(Path("out.json")) is None


def test_a_server_config_of_a_held_capsule_is_not_rewritten(
    capsule: Path, tmp_path: Path
) -> None:
    (tmp_path / "server.yaml").write_text("{}\n")
    (capsule / "link.yaml").symlink_to(tmp_path / "server.yaml")
    (capsule / "server.yaml").write_text("{}\n")
    before = _snapshot(capsule)
    _hold(capsule)
    for name in ("server.yaml", "link.yaml"):
        args = ["server", "scim-map-group", "g", "writer", "--config", str(capsule / name)]
        code, output = _run(capsule, *args)
        assert code == 2, output
        assert "legal hold" in output
    assert _snapshot(capsule) == before


# --- a name the command chooses in a directory it is given ---------------------------------

#: What to run for a capsule, with ``{dir}`` for the directory the command writes into.
Named = Callable[[Path], list[str]]


def _bag(capsule: Path) -> list[str]:
    run_id = "01KR2E9P1TRANFT6EP0JAMTTQM"
    return ["export-examiner", "bagit", run_id, "--data-dir", str(capsule), "--output-dir", "{dir}"]


def _annex(capsule: Path) -> list[str]:
    return ["export-annex-iv", str(capsule), "--deployment-id", "d1", "--output-dir", "{dir}"]


def _a2a(capsule: Path) -> list[str]:
    card = capsule.parents[2] / "card.json"
    card.write_text(json.dumps({"name": "a", "url": "https://a.example", "version": "1"}))
    out = str(capsule.parents[2] / "facet.json")
    return ["a2a-card", "capture", "--card", str(card), "--out", out, "--outputs", "{dir}"]


def _blob(capsule: Path) -> list[str]:
    return ["export-blob", "-c", str(capsule), "--dest", "{dir}", "--allow-unsafe-skips"]


def _view(capsule: Path) -> list[str]:
    return ["view", "save", "v", "--select", "count()", "--force", "--views-dir", "{dir}"]


def _drafts(capsule: Path) -> list[str]:
    record = {"request": {"model": "some-model-1"}, "provider": "openai"}
    other = capsule.parent / "calls"
    shutil.copytree(capsule, other)
    (other / "model-calls.jsonl").write_text(json.dumps(record) + "\n")
    return ["suggest-register", str(other), "--draft-only", "--output-dir", "{dir}"]


def _dashboard(capsule: Path) -> list[str]:
    widget = {
        "$novafabricWidget": True,
        "version": 1,
        "id": "w",
        "title": "w",
        "query": {"select": ["count()"], "group_by": ["status"], "since": "3650d"},
        "presentation": {"chart": "bar"},
    }
    store = capsule.parents[1] / "dashboards"
    store.mkdir()
    (store / "w.widget.json").write_text(json.dumps(widget))
    return ["dashboard", "export", "w", "--out", "{dir}"]


NAMED = [_bag, _annex, _a2a, _blob, _view, _drafts, _dashboard]


def _seed(path: Path, written: Path) -> None:
    """A file the command would replace: a draft only while it is as generated."""
    if written.read_bytes().startswith(b"# generated draft"):
        digest = hashlib.sha256(OLD).hexdigest()
        path.write_bytes(f"# generated draft, sha256 {digest}\n".encode() + OLD)
    else:
        path.write_bytes(OLD)


@pytest.mark.parametrize("kind", ["file", "link"])
@pytest.mark.parametrize("writer", NAMED)
def test_a_name_the_command_chooses_is_not_replaced_under_a_hold(
    capsule: Path, tmp_path: Path, writer: Named, kind: str
) -> None:
    args = writer(capsule)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    _, first = _run(capsule, *(str(scratch) if a == "{dir}" else a for a in args))
    names = [p.name for p in scratch.iterdir() if p.is_file()]
    assert names, first
    for name in names:
        if kind == "file":
            _seed(capsule / name, scratch / name)
        else:
            (capsule / name).symlink_to(tmp_path / f"missing-{name}")
    before = _snapshot(capsule)
    _hold(capsule)
    code, output = _run(capsule, *(str(capsule) if a == "{dir}" else a for a in args))
    assert code in (1, 2), output  # a command reports its own failures as 1
    assert "legal hold" in output
    assert _snapshot(capsule) == before
    for name in names:
        assert (capsule / name).is_symlink() == (kind == "link")
        assert not (tmp_path / f"missing-{name}").exists()

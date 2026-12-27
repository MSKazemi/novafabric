"""Commands that name their own output file never write through a link there.

The name is one the command made: in the working directory, in a folder the user gave, or
beside another output. A link or hard link found at it is replaced and what it pointed to
is left as it was. A path the user typed is still written as ``open()`` writes it.
``tests/test_export_output_writes.py`` holds the same rule for the capsule exports.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from typer.testing import CliRunner

from novafabric._safe_path import publish_text
from novafabric.a2a.card import build_facet, export_filename
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app
from novafabric.cli.suggest_register import _digest_line, _write_unless_edited
from novafabric.compliance.export.gdpr_ropa import GDPRRoPAExporter
from novafabric.compliance.export.nist_rmf import NISTAIRMFReporter
from novafabric.evidence.signing import generate_keypair
from novafabric.session.replay import write_session_replay_result
from novafabric.support_bundle import build_support_bundle

runner = CliRunner()

KINDS = ["symlink", "hardlink"]
KEPT = b"kept"
CARD = {"name": "agent", "url": "https://agent.example", "version": "1"}


@pytest.fixture(autouse=True)
def _here(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run in an empty folder with a data root, registry and keyring of its own."""
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nf"))
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(tmp_path / "reg.db"))


def _run(*args: str) -> str:
    result = runner.invoke(app, list(args))
    assert result.exit_code == 0, result.output
    return result.output


def _capture(tmp_path: Path) -> Path:
    orch = CaptureOrchestrator(base_dir=tmp_path / "store" / "capsules")
    return orch.run(command=[sys.executable, "-c", "pass"]).capsule_dir


def _plant(planted: Path, victim: Path, kind: str, content: bytes = KEPT) -> None:
    victim.write_bytes(content)
    planted.parent.mkdir(parents=True, exist_ok=True)
    if kind == "symlink":
        planted.symlink_to(victim)
    else:
        os.link(victim, planted)


def _assert_replaced(planted: Path, victim: Path, content: bytes = KEPT) -> None:
    assert victim.read_bytes() == content
    assert not planted.is_symlink() and planted.stat().st_nlink == 1
    assert planted.read_bytes() != content


# --- a file name the command makes up, with an option that names another ---------------------

#: ``tmp_path`` to the arguments, the default file in the working directory and the option.
Command = Callable[[Path], tuple[list[str], str, str]]


def _bind(tmp_path: Path) -> tuple[list[str], str, str]:
    args = ["evidence", "bind", str(_capture(tmp_path)), "--profile", "nist-ai-rmf"]
    return args, "criterion-bindings.json", "--output"


def _incident(tmp_path: Path) -> tuple[list[str], str, str]:
    output = _run(
        "incident", "open", "--title", "t", "--classification", "other",
        "--severity", "high", "--occurred-at", "2026-12-01T00:00:00+00:00",
    )  # fmt: skip
    number = output.split("Opened incident ")[1].split()[0]
    args = ["incident", "export", number, "--format", "dora"]
    return args, f"incident-{number}-dora.json", "--output"


def _audit_bundle(tmp_path: Path) -> tuple[list[str], str, str]:
    _capture(tmp_path)
    args = ["audit", "bundle", "--data-dir", str(tmp_path / "store")]
    return args, "audit-bundle.zip", "--output"


def _consent(tmp_path: Path) -> tuple[list[str], str, str]:
    from novafabric.hitl.consent import build_consent_receipt, record_consent

    receipt = build_consent_receipt(
        consent_id="consent-0001",
        subject_ref="human:fp:9f2c4a1b7e0d5638",
        purpose="dpv:ServiceProvision",
        action=["dpv:Store"],
        given_at="2026-01-01T00:00:00Z",
    )
    capsule = tmp_path / "consented"
    capsule.mkdir()
    manifest = record_consent({"run_id": "run-1"}, receipt).capsule
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False))
    key, _ = generate_keypair(tmp_path / "keys")
    args = ["consent", "attest", "--capsule", str(capsule), "--key", str(key)]
    return args, "run-1.consent.intoto.json", "--output"


def _slsa(tmp_path: Path) -> tuple[list[str], str, str]:
    _run("register", str(Path(__file__).parent / "fixtures" / "valid_model.yaml"))
    args = ["promote", "direct", "fraud-model@1.0.0", "--to", "staging", "--slsa-provenance"]
    return [*args, "--identity", "tester"], "fraud-model-1.0.0.slsa.json", "--slsa-out"


COMMANDS: list[Command] = [_bind, _incident, _audit_bundle, _consent, _slsa]


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("command", COMMANDS)
def test_a_default_name_is_never_written_through(
    command: Command, kind: str, tmp_path: Path
) -> None:
    args, name, _ = command(tmp_path)
    victim = tmp_path / "victim"
    _plant(Path(name), victim, kind)

    _run(*args)

    _assert_replaced(Path(name), victim)


@pytest.mark.parametrize("command", COMMANDS)
def test_a_linked_output_the_user_named_is_followed(command: Command, tmp_path: Path) -> None:
    args, _, option = command(tmp_path)
    target = tmp_path / "real"
    link = tmp_path / "latest"
    _plant(link, target, "symlink", b"earlier")

    _run(*args, option, str(link))

    assert link.is_symlink()
    assert target.read_bytes() != b"earlier"


# --- a name made inside a folder the user gave, or beside another output ----------------------


def _a2a(tmp_path: Path, folder: Path) -> tuple[list[str], str]:
    card = tmp_path / "card.json"
    card.write_text(json.dumps(CARD))
    args = ["a2a-card", "capture", "--card", str(card), "--outputs", str(folder)]
    args += ["--out", str(tmp_path / "facet.json")]
    return args, export_filename(build_facet(CARD).card_fingerprint)


def _widget(tmp_path: Path) -> None:
    widget = {
        "$novafabricWidget": True,
        "version": 1,
        "id": "w",
        "title": "w",
        "query": {"select": ["count()"], "group_by": ["status"], "since": "3650d"},
        "presentation": {"chart": "bar"},
    }
    store = tmp_path / "nf" / "dashboards"
    store.mkdir(parents=True)
    (store / "w.widget.json").write_text(json.dumps(widget))


def _dashboard(tmp_path: Path, folder: Path) -> tuple[list[str], str]:
    _widget(tmp_path)
    return ["dashboard", "export", "w", "--out", str(folder)], "w.widget.json"


def _annex(tmp_path: Path, folder: Path) -> tuple[list[str], str]:
    args = ["export-annex-iv", str(_capture(tmp_path)), "--output-dir", str(folder)]
    return [*args, "--deployment-id", "d1"], "annex-iv-d1.jsonld"


def _dsse(tmp_path: Path, folder: Path) -> tuple[list[str], str]:
    key, _ = generate_keypair(tmp_path / "keys")
    args = ["export-evidence", str(_capture(tmp_path)), "--key", str(key), "--dsse"]
    return [*args, "--output", str(folder / "b.zip")], "b.zip.dsse.json"


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("command", [_a2a, _dashboard, _annex, _dsse])
def test_a_name_made_in_a_folder_is_never_written_through(
    command: Callable[[Path, Path], tuple[list[str], str]], kind: str, tmp_path: Path
) -> None:
    folder = tmp_path / "shared"
    folder.mkdir()
    args, name = command(tmp_path, folder)
    victim = tmp_path / "victim"
    _plant(folder / name, victim, kind)

    _run(*args)

    _assert_replaced(folder / name, victim)


def test_a_linked_dashboard_file_the_user_named_is_followed(tmp_path: Path) -> None:
    _widget(tmp_path)
    target = tmp_path / "real"
    link = tmp_path / "latest.json"
    _plant(link, target, "symlink", b"earlier")

    _run("dashboard", "export", "w", "--out", str(link))

    assert link.is_symlink()
    assert target.read_bytes() != b"earlier"


@pytest.mark.parametrize("kind", KINDS)
def test_a_draft_name_is_never_written_through(kind: str, tmp_path: Path) -> None:
    # A file that reads as a generated draft, so it is not kept as one the user edited.
    generated = _digest_line(b"old\n") + b"\nold\n"
    draft = tmp_path / "drafts" / "model-m.yaml"
    victim = tmp_path / "victim"
    _plant(draft, victim, kind, generated)

    _write_unless_edited(draft, b"new\n")

    _assert_replaced(draft, victim, generated)


@pytest.mark.parametrize("kind", KINDS)
def test_a_session_replay_result_is_never_written_through(kind: str, tmp_path: Path) -> None:
    planted = tmp_path / "out" / "session_replay_result.json"
    victim = tmp_path / "victim"
    _plant(planted, victim, kind)
    result = SimpleNamespace(to_json_dict=lambda: {"ok": True})

    write_session_replay_result(result, tmp_path / "out")  # type: ignore[arg-type]

    _assert_replaced(planted, victim)


@pytest.mark.parametrize("kind", KINDS)
def test_a_default_support_bundle_is_never_written_through(kind: str, tmp_path: Path) -> None:
    planted = tmp_path / "bundle.tar.gz"
    victim = tmp_path / "victim"
    _plant(planted, victim, kind)
    victim.chmod(0o644)

    build_support_bundle(planted, chosen=False)

    _assert_replaced(planted, victim)
    assert planted.stat().st_mode & 0o777 == 0o600
    assert victim.stat().st_mode & 0o777 == 0o644


def test_a_linked_support_bundle_the_user_named_is_followed(tmp_path: Path) -> None:
    target = tmp_path / "real"
    link = tmp_path / "latest.tar.gz"
    _plant(link, target, "symlink", b"earlier")

    _run("support-bundle", "--output", str(link))

    assert link.is_symlink()
    assert target.read_bytes() != b"earlier"


# --- RoPA and NIST AI RMF: the command takes a typed path only ------------------------------


@pytest.mark.parametrize("command", ["export-ropa", "export-nist-rmf"])
def test_a_linked_report_the_user_named_is_followed(command: str, tmp_path: Path) -> None:
    target = tmp_path / "real"
    link = tmp_path / "latest.json"
    _plant(link, target, "symlink", b"earlier")

    _run(command, str(_capture(tmp_path)), "--output", str(link))

    assert link.is_symlink()
    assert json.loads(target.read_text(encoding="utf-8"))


@pytest.mark.parametrize("kind", KINDS)
def test_a_report_name_a_caller_made_is_never_written_through(kind: str, tmp_path: Path) -> None:
    capsule = _capture(tmp_path)
    ropa = GDPRRoPAExporter(operator_config={})
    rmf = NISTAIRMFReporter()
    writes: dict[str, Callable[[Path], Path]] = {
        "ropa.json": lambda path: ropa.export_json(
            ropa.build_ropa_document([capsule]), path, chosen=False
        ),
        "rmf.json": lambda path: rmf.export_json(
            rmf.build_report(capsule), path, chosen=False
        ),
    }
    for name, write in writes.items():
        victim = tmp_path / f"victim-{name}"
        _plant(tmp_path / name, victim, kind)

        write(tmp_path / name)

        _assert_replaced(tmp_path / name, victim)


# --- the helper ------------------------------------------------------------------------------


@pytest.mark.parametrize("encoding", ["utf-8", None])
def test_publish_text_writes_the_bytes_write_text_writes(
    encoding: str | None, tmp_path: Path
) -> None:
    text = "one\ntwo\r\nthree\n"
    (tmp_path / "plain").write_text(text, encoding=encoding)

    publish_text(tmp_path / "published", text, chosen=True, encoding=encoding)

    assert (tmp_path / "published").read_bytes() == (tmp_path / "plain").read_bytes()


@pytest.mark.parametrize("chosen", [True, False])
def test_publish_text_makes_no_folder_and_names_the_path_as_open_does(
    chosen: bool, tmp_path: Path
) -> None:
    path = tmp_path / "missing" / "out.json"

    with pytest.raises(FileNotFoundError) as refused:
        publish_text(path, "x", chosen=chosen)

    assert not path.parent.exists()
    assert refused.value.filename == str(path)

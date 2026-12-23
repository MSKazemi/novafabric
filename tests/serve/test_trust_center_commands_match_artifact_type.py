"""Every command the Trust Center shows runs on the artifact it is shown for (#271).

The Trust Center (``ui/dashboard/src/components/dashboard/trust/checks.ts``) shows
offline commands for two kinds of artifact: a capsule directory (``nova verify --json
<capsule_dir>`` and its anchor variants, ``nova validate <capsule_dir>``) and an
Evidence Bundle ZIP exported with ``nova export-evidence`` (``nova verify
<bundle>.zip``). The CLI refuses ``--json`` and ``--strict`` on a ``.zip`` (exit 2), so a
``--json`` line labelled for a bundle would hand an auditor a command that cannot run.

This guard reads every displayed command template out of the TypeScript source and
classifies it through ``ARTIFACT_TABLE`` below, keyed by the command's key (the
``verifyCommands`` entry, or the exported function that returns the command). It then
builds a real sealed capsule and a real bundle exported from it, and runs each command
through the in-process CLI (``CliRunner``, never a subprocess):

* on its own artifact it is never a usage error (exit 2) and never a crash, and the
  plain ``--json`` and bundle commands exit 0;
* on the other artifact, a command the UI does not offer for it is refused (exit 2 for
  ``--json``/``--strict`` on a ZIP; ``nova validate`` rejects a ZIP with exit 1), and
  where the CLI accepts both kinds (plain ``nova verify``) the table says so.

The table must cover every ``nova …`` command literal in ``checks.ts``, so a new
displayed command cannot skip this guard.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import shlex
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from typer.testing import CliRunner, Result

from novafabric.capture.finalize import evidence_digests
from novafabric.cli.main import app as cli_app
from novafabric.evidence.bundle import REQUIRED_CAPSULE_FILES
from novafabric.evidence.signing import generate_keypair
from novafabric.trust.novaseal import KeyConfig, NovaSeal

RUN_ID = "01HTRUSTARTIFACTTYPE00000"
_ENV_DIRS = ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME")
_TRUST_DIR = (
    Path(__file__).resolve().parents[2] / "ui" / "dashboard" / "src" / "components" / "dashboard"
) / "trust"
_CHECKS_TS = _TRUST_DIR / "checks.ts"

CAPSULE_DIR = "capsule directory"
BUNDLE_ZIP = "Evidence Bundle ZIP"
_REFUSED_ON_ZIP = "is supported for capsule directories"

runner = CliRunner()


@dataclass(frozen=True)
class Expect:
    """What the CLI does with one displayed command, on each kind of artifact."""

    artifact: str
    on_own: frozenset[int]
    on_other: frozenset[int]
    why: str


# Keyed by the command key in checks.ts: a ``verifyCommands`` entry, or the exported
# function that returns a command. Exit 1 on the command's own artifact is allowed
# only where the throwaway fixture decides the verdict, never a usage error: a
# self-signed signer certificate reused as the CA bundle, no RFC 3161 token while
# --tsa-ca-bundle is given, a --strict run, a minimal capsule.yaml that nova
# validate checks against the full schema.
ARTIFACT_TABLE: dict[str, Expect] = {
    "json": Expect(
        CAPSULE_DIR,
        frozenset({0}),
        frozenset({0}),
        "--json on a .zip reports the bundle (kind evidence_bundle), not a capsule",
    ),
    "caBundle": Expect(
        CAPSULE_DIR,
        frozenset({0, 1}),
        frozenset({2}),
        "--json is refused on a .zip; on the capsule the throwaway CA decides 0 or 1",
    ),
    "tsaBundle": Expect(
        CAPSULE_DIR,
        frozenset({0, 1}),
        frozenset({0, 1}),
        "--tsa-ca-bundle also applies to a bundle's own timestamp; the fixture carries no "
        "RFC 3161 token",
    ),
    "sealConfig": Expect(
        CAPSULE_DIR,
        frozenset({0, 1}),
        frozenset({2}),
        "--json is refused on a .zip; the sealer's log decides the verdict",
    ),
    "strict": Expect(
        CAPSULE_DIR,
        frozenset({0, 1}),
        frozenset({2}),
        "--strict is refused on a .zip; on the capsule it is a verdict",
    ),
    "validateCommand": Expect(
        CAPSULE_DIR,
        frozenset({0, 1}),
        frozenset({1}),
        "nova validate reads a .zip as an asset spec and rejects it",
    ),
    "bundleVerifyCommand": Expect(
        BUNDLE_ZIP,
        frozenset({0}),
        frozenset({0}),
        "plain nova verify also takes a capsule directory, so the bundle line is never "
        "refused; the UI labels it for exported bundles only",
    ),
}

# Template literals in checks.ts that start with "nova " but are prose, not commands.
_PROSE_PREFIXES = ("nova verify exits 0, but",)


# ── reading the displayed commands out of checks.ts ────────────────────────────


def _code(path: Path) -> str:
    """The TypeScript source without ``/* … */`` blocks and ``//`` comment lines."""
    text = re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.S)
    return "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("//"))


def _nova_literals(code: str) -> list[str]:
    return re.findall(r"`(nova [^`]*)`", code)


def _displayed_commands() -> dict[str, str]:
    """Every displayed command as ``{key: template}`` (one ``${…}`` = the artifact)."""
    code = _code(_CHECKS_TS)
    block = code.split("export function verifyCommands", 1)[1].split("\n}\n", 1)[0]
    found = dict(re.findall(r"^\s+(\w+): `(nova [^`]*)`,?$", block, flags=re.M))
    functions = re.findall(r"export function (\w+)\([^)]*\)[^{]*\{\s*return `(nova [^`]*)`;", code)
    for name, template in functions:
        assert name not in found, name
        found[name] = template
    # Guards the parsers: an empty parse must not pass vacuously.
    assert {"json", "strict", "validateCommand", "bundleVerifyCommand"} <= set(found), found
    return found


def _argv(template: str, artifact: Path, fill: dict[str, Path]) -> list[str]:
    """The displayed command as argv for the in-process CLI (``nova`` dropped)."""
    assert len(re.findall(r"\$\{", template)) == 1, template
    text = re.sub(r"\$\{[^}]*\}", lambda _m: shlex.quote(str(artifact)), template)
    for placeholder, path in fill.items():
        text = text.replace(placeholder, shlex.quote(str(path)))
    assert "<" not in text, f"unfilled placeholder in {text!r}"
    argv = shlex.split(text)
    assert argv[0] == "nova", argv
    return argv[1:]


# ── a clean environment ────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Fresh HOME/XDG dirs, no NovaFabric variables, a private audit log."""
    for name in list(os.environ):
        if name.startswith(("NOVAFABRIC_", "NOVA_")):
            monkeypatch.delenv(name)
    for var in _ENV_DIRS:
        path = tmp_path / "env" / var.lower()
        path.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv(var, str(path))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    yield
    # `nova verify --seal-config` writes this straight into os.environ, which
    # monkeypatch does not track.
    os.environ.pop("NOVAFABRIC_SEAL_CONFIG", None)


def _invoke(argv: list[str]) -> Result:
    result = runner.invoke(cli_app, argv)
    # Do not let one command's --seal-config change the next command's verdict.
    os.environ.pop("NOVAFABRIC_SEAL_CONFIG", None)
    return result


# ── the two artifacts: a sealed capsule and the bundle exported from it ────────


@dataclass(frozen=True)
class Artifacts:
    capsule: Path
    bundle: Path
    fill: dict[str, Path]


def _identity(root: Path) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    key_path = root / "seal.key"
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "trust-artifact-type")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    cert_path = root / "seal.crt"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return key_path, cert_path


def _artifacts(tmp_path: Path) -> Artifacts:
    """A really-sealed capsule holding every file export needs, and its real bundle."""
    capsule = tmp_path / "runs" / RUN_ID
    (capsule / "outputs").mkdir(parents=True)
    (capsule / "inputs").mkdir()
    (capsule / "outputs" / "stdout.txt").write_text("hello\n")
    (capsule / "redaction-proof.json").write_text(
        json.dumps(
            {
                "proof_id": "trust-artifact-type",
                "chain_hash": "sha256:" + hashlib.sha256(b"trust-artifact-type").hexdigest(),
                "findings_count": {"total": 0},
                "scanner": {"name": "test"},
                "unsafe_skips": [],
            }
        )
    )
    for name in REQUIRED_CAPSULE_FILES:
        if name != "capsule.yaml" and not (capsule / name).exists():
            (capsule / name).write_text("")
    manifest: dict[str, object] = {"run_id": RUN_ID, "status": "success"}
    manifest["evidence_digests"] = evidence_digests(capsule)
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))

    sealer = tmp_path / "sealer"
    sealer.mkdir()
    key_path, cert_path = _identity(sealer)
    merkle_db = sealer / "merkle.db"
    seal = NovaSeal(
        config=KeyConfig(profile="local", key_path=str(key_path), cert_path=str(cert_path)),
        tsa_url="",
        db_path=str(merkle_db),
    )
    sealed = seal.seal(manifest)
    seal.__dict__["_merkle"].close()
    seal_dir = capsule / ".seal"
    seal_dir.mkdir()
    (seal_dir / "manifest.dsse").write_bytes(sealed.dsse_envelope)
    (seal_dir / "log-entry.json").write_text(json.dumps(sealed.log_entry))

    priv, _pub = generate_keypair(tmp_path / "keys")
    bundle = tmp_path / "evidence.zip"
    exported = _invoke(
        ["export-evidence", str(capsule), "--key", str(priv), "--output", str(bundle)]
    )
    assert isinstance(exported.exception, (SystemExit, type(None))), repr(exported.exception)
    assert exported.exit_code == 0, exported.output
    assert bundle.is_file()

    novaseal_yaml = tmp_path / "novaseal.yaml"
    novaseal_yaml.write_text(
        yaml.safe_dump(
            {
                "profile": "local",
                "key_path": str(key_path),
                "cert_path": str(cert_path),
                "merkle_db": str(merkle_db),
            }
        )
    )
    fill = {
        "<ca-bundle.pem>": cert_path,
        "<tsa-ca.pem>": cert_path,
        "<sealer-novaseal.yaml>": novaseal_yaml,
    }
    return Artifacts(capsule=capsule, bundle=bundle, fill=fill)


def _own_and_other(expect: Expect, art: Artifacts) -> tuple[Path, Path]:
    if expect.artifact == CAPSULE_DIR:
        return art.capsule, art.bundle
    assert expect.artifact == BUNDLE_ZIP, expect
    return art.bundle, art.capsule


# ── tests ──────────────────────────────────────────────────────────────────────


def test_the_table_covers_every_command_the_trust_center_shows() -> None:
    commands = _displayed_commands()
    assert set(commands) == set(ARTIFACT_TABLE), (sorted(commands), sorted(ARTIFACT_TABLE))
    # Every `nova …` literal in the code is a classified command or known prose, so a
    # command added anywhere in checks.ts (not only in verifyCommands) is caught.
    literals = _nova_literals(_code(_CHECKS_TS))
    prose = [lit for lit in literals if lit.startswith(_PROSE_PREFIXES)]
    assert sorted(set(literals) - set(prose)) == sorted(set(commands.values())), literals
    assert len(literals) - len(prose) == len(commands), literals
    # The other Trust Center files render commands from checks.ts and build none.
    for path in sorted(_TRUST_DIR.glob("*.ts*")):
        if path != _CHECKS_TS:
            assert _nova_literals(_code(path)) == [], path


def test_each_command_is_built_on_its_own_artifact_placeholder() -> None:
    """A bundle line names the ``.zip`` placeholder and no flag the CLI refuses on a ZIP.

    ``nova verify`` routes on the ``.zip`` suffix, so the placeholder an auditor
    replaces must keep it; a capsule line never takes the bundle placeholder.
    """
    placeholder = re.search(r"export const BUNDLE_PLACEHOLDER = '([^']+)';", _code(_CHECKS_TS))
    assert placeholder is not None
    assert placeholder.group(1).endswith(".zip"), placeholder.group(1)
    bundle_keys = []
    for key, template in _displayed_commands().items():
        artifact = re.search(r"\$\{([^}]*)\}", template)
        assert artifact is not None, (key, template)
        if ARTIFACT_TABLE[key].artifact == BUNDLE_ZIP:
            bundle_keys.append(key)
            assert "--json" not in template and "--strict" not in template, (key, template)
            assert "BUNDLE_PLACEHOLDER" in artifact.group(1), (key, template)
            assert "capsulePath" not in artifact.group(1), (key, template)
        else:
            assert "BUNDLE_PLACEHOLDER" not in artifact.group(1), (key, template)
    # Not vacuous: the bundle line exists.
    assert bundle_keys == ["bundleVerifyCommand"], bundle_keys


@pytest.mark.parametrize("key", sorted(ARTIFACT_TABLE))
def test_each_command_runs_on_its_own_artifact_and_not_on_the_other(
    key: str, tmp_path: Path
) -> None:
    template = _displayed_commands()[key]
    expect = ARTIFACT_TABLE[key]
    art = _artifacts(tmp_path)
    own, other = _own_and_other(expect, art)

    on_own = _invoke(_argv(template, own, art.fill))
    assert isinstance(on_own.exception, (SystemExit, type(None))), (key, repr(on_own.exception))
    assert on_own.exit_code in expect.on_own, (key, expect.why, on_own.exit_code, on_own.output)
    assert _REFUSED_ON_ZIP not in " ".join(on_own.output.split()), (key, on_own.output)
    if "--json" in template:
        # The verifier's own verdict on the capsule, not a refusal.
        assert "valid" in json.loads(on_own.stdout), (key, on_own.stdout)

    on_other = _invoke(_argv(template, other, art.fill))
    assert isinstance(on_other.exception, SystemExit) or (
        on_other.exception is None and on_other.exit_code == 0
    ), (key, repr(on_other.exception))
    assert on_other.exit_code in expect.on_other, (
        key,
        expect.why,
        on_other.exit_code,
        on_other.output,
    )
    if expect.on_other == frozenset({2}):
        # Refused by name, not by an unrelated usage error.
        assert _REFUSED_ON_ZIP in " ".join(on_other.output.split()), (key, on_other.output)


def test_the_bundle_command_verifies_the_exported_bundle(tmp_path: Path) -> None:
    art = _artifacts(tmp_path)
    result = _invoke(_argv(_displayed_commands()["bundleVerifyCommand"], art.bundle, {}))
    assert isinstance(result.exception, (SystemExit, type(None))), repr(result.exception)
    assert result.exit_code == 0, result.output
    assert "Evidence Bundle verification PASSED" in result.output

"""Every verify, export and assure entry point leaves the capsule exactly as it was.

Bytes **and** modification times, of every entry, on success and on refusal. The seal
check is configured to read a Merkle log whose writer is still connected, so nothing
may be created or changed beside the log either.

A new command or route with such a name fails ``test_every_command_is_accounted_for``
until it has a row here or a reason why it reads no capsule.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import typer
from _adverse_action_capsule import call, make_capsule, valid_facet
from _seal_capsule import seal_in_place
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.serve.app import create_app
from novafabric.serve.introspect import iter_routes
from novafabric.serve.report_registry import REPORTS
from novafabric.serve.routers.compliance_exports import EXPORT_KINDS
from novafabric.trust.novaseal.merkle import MerkleLog

_NAMES = re.compile(r"verify|export|assure|attest|audit|report|bundle|proof|check|radar|validate")
#: Route and body placeholders that name the capsule.
_IDS = ("{run_id}", "{capsule_id}")
TOKEN = "t" * 32
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}

#: command -> (arguments, exit code on a capsule whose seal verifies). ``{cap}`` capsule
#: directory, ``{run}`` its id, ``{base}`` the capsule store, ``{data}`` its parent,
#: ``{out}`` an empty output directory, ``{doc}`` an unrelated JSON file, ``{catalog}`` a
#: control catalog, ``{key}`` an Ed25519 key, ``{log}`` the Merkle log. The exit code
#: shows the command got as far as it does with this capsule: a usage error reads nothing
#: and would prove nothing.
COMMANDS: dict[str, tuple[str, int]] = {
    "assure": ("{cap}", 1),
    "assure-baseline pin": (
        "--capsule {cap} --run {run} --id b --criterion goal --pinned-at "
        "2026-01-01T00:00:00Z --out {out}/pin.json",
        0,
    ),
    "assure-baseline verify": ("--pin {doc} --capsule {cap} --run {run}", 2),
    "audit bundle": ("--data-dir {data} --output {out}/audit.zip", 0),
    # 1: below the default threshold, because the capsule holds no score or eval result
    "audit coverage": ("--data-dir {data}", 1),
    "audit map": ("--data-dir {data} --capsule {run}", 0),
    "audit report": ("--data-dir {data} --output {out}/report.json", 0),
    "capture-ui verify": ("--capsule {cap}", 0),
    "consent attest": ("--capsule {cap} --key {key} --output {out}/consent.json", 1),
    "consent verify": ("--capsule {cap}", 2),
    "consent verify-attestation": ("--capsule {cap} --attestation {doc} --public-key {doc}", 1),
    "embodied sim2real verify": ("--capsule {cap}", 2),
    "embodied trajectory verify": ("--capsule {cap}", 2),
    "energy report": ("{cap}", 0),
    "energy verify": ("{cap}", 0),
    "euaiact export": ("--capsules-dir {base} --output {out}/euaiact.json", 0),
    "eval contamination-check": ("{cap}", 0),
    "eval export-inspect": ("{cap} --output {out}/inspect.json", 0),
    "eval suite-chain verify": ("{doc} --capsule {cap}", 2),
    "evidence attest-replay": ("{cap} --key {key} --output {out}/replay.json", 2),
    # {doc} is no list of run IDs, so it is refused once every capsule has been read.
    "evidence export-selection": (
        "{cap} --population {doc} --key {key} --output {out}/handover.zip",
        1,
    ),
    "evidence check-admissibility": ("{doc} --capsule {cap}", 3),
    # 3: no trusted key is given and the capsule holds no MCP call, so nothing is established
    "evidence k8s-audit bind": ("{cap} --statement {doc} --output {out}/binding.json", 3),
    "export": ("{cap} --html --output {out}/view.html", 0),
    "export-adverse-action": ("--run-id {run} --capsule-dir {base} --out {out}/aa", 0),
    "export-aibom": ("{cap} --output {out}/aibom.json", 0),
    "export-annex-iv": ("{cap} --output-dir {out} --deployment-id d", 0),
    "export-blob": ("--capsule {cap} --dest {out}/blob --allow-unsafe-skips", 0),
    "export-c2pa": ("{cap} --output {out}/c2pa.json", 0),
    "export-cat": ("--run-id {run} --capsule-dir {base} --out {out}/cat", 0),
    "export-compliance genai-profile": ("{cap} --out {out}/genai.json", 0),
    "export-compliance iso42001": ("--catalog {catalog} --capsule {cap} --out {out}/iso.json", 0),
    "export-evidence": ("{cap} --output {out}/evidence.zip --key {key}", 0),
    "export-examiner bagit": ("{run} --output-dir {out}/bag --data-dir {cap}", 0),
    "export-examiner iso42001": (
        "--output {out}/iso.zip --data-dir {base} --period 2026-01-01/2026-12-31",
        0,
    ),
    "export-examiner pccp": (
        "--baseline {run} --proposed {run} --output {out}/pccp.zip --data-dir {base}",
        0,
    ),
    "export-hipaa-proof": ("{cap} --output {out}/hipaa.json", 0),
    "export-model-independence": ("--model m --data-dir {data} --capsule-id {run}", 0),
    "export-nis2": ("{cap} --output {out}/nis2.json --incident-id i-1", 0),
    "export-nist-rmf": ("{cap} --output {out}/rmf.json", 0),
    "export-rocrate": ("{cap} --output {out}/crate.zip", 0),
    "export-rocrate-science": ("--capsule {cap} --out {out}/science", 1),
    "export-ropa": ("{cap} --output {out}/ropa.json", 0),
    "export-system-card": ("{cap} --output {out}/card.json", 0),
    "hitl context verify": ("--capsule {cap}", 2),
    "insurance coverage check": (
        "--capsule {cap} --exclusions {doc} --facts {doc} --event-kind k",
        0,
    ),
    "insurance sla verify": ("--capsule {cap} --sla {doc} --observed {doc}", 2),
    "ledger verify": ("{cap} --merkle-db {log}", 10),
    "lineage export-prov": ("{cap} --output {out}/prov.json", 0),
    "model chain verify": ("--capsule {cap}", 3),
    "preservation ltv verify": ("--capsule {cap}", 2),
    "preservation reseal verify": ("--capsule {cap}", 2),
    "provenance verify": ("--capsule {cap}", 0),
    "report": ("--output {out}/report.md", 0),
    "run validate-distributed": ("{cap}", 1),
    "safety-case verify": ("{doc} --capsule {cap}", 1),
    "science lab verify": ("--capsule {cap}", 1),
    "science receipt verify": ("--capsule {cap}", 1),
    "seal log verify": ("--db {log}", 0),
    "seal verify": ("{run} --data-dir {data} --db {log} --insecure-self-signed", 9),
    "support-bundle": ("--output {out}/support.zip", 0),
    "trust-path verify": ("--capsule {cap} --anchor a", 2),
    "trust-radar": ("--capsule {cap}", 0),
    "validate": ("{cap}", 1),
    "verify": ("{cap}", 0),
}

#: Commands that read the named document, log or store, never a capsule.
NO_CAPSULE = (
    "a2a-card verify",
    "aibom validate",
    "assure-alarm check",
    "assure-canary record",
    "assure-case",
    "assure-coverage",
    "assure-impact report",
    "assure-run check",
    "assure-run record",
    "audit verify",
    "audit-log export",
    "audit-log tail",
    "backup verify",
    # Reads a sample index and the bundles beside it, never a capsule directory.
    "evidence verify-sample",
    "cost report",
    "dashboard export",
    "dashboard validate",
    "eval card verify",
    "eval dataset-version verify",
    "evidence k8s-audit import",
    "evidence k8s-audit verify",
    # Reads a capsule only with ``--capsule`` and a statement that names it; that it changes
    # nothing is tested in tests/evidence/test_runai_capsule_binding.py.
    "evidence runai verify",
    "export-accessibility-claim",
    "export-citizen-explanation",
    "export-compliance gpai53",
    "export-compliance pmm",
    "export-control-attestation",
    "export-election-disclosure",
    "export-foia",
    "export-model-risk",
    "export-part11",
    "export-public-annex-viii",
    "export-public-disclosure",
    "export-public-incident",
    "export-rai-scorecard",
    "export-retention",
    "export-transparency-register",
    "export-whistleblower",
    "incident export",
    "kg audit",
    "lineage export-graph",
    "mcp card validate",
    "mcp risk-report",
    "passport verify",
    "replay-equivalence check",
    "safety-case export",
    "seal migrate-bundles",  # --apply copies between seal bundle stores, never into a capsule
    "server usage export",
    "session export",
    "session verify-bundle",
    "storage validate",
    "subject-proof",
    "verify-envelope",
)

#: command -> why it adds to the capsule. It records evidence; it neither verifies nor exports.
WRITES_BY_DESIGN = {"energy attest": "writes the capsule's energy-receipts.jsonl"}


def _commands() -> set[str]:
    def walk(command: Any, path: list[str]) -> Iterator[str]:
        children = getattr(command, "commands", None)
        if not children:
            yield " ".join(path)
            return
        for name, child in children.items():
            yield from walk(child, [*path, name])

    return {name for name in walk(typer.main.get_command(app), []) if _NAMES.search(name)}


def test_every_command_is_accounted_for() -> None:
    known = set(COMMANDS) | set(NO_CAPSULE) | set(WRITES_BY_DESIGN)

    assert _commands() - known == set()
    assert known - _commands() == set()


@dataclass(frozen=True)
class Stack:
    cap: Path
    run: str
    base: Path
    out: Path
    doc: Path
    log: Path
    catalog: Path
    key: Path
    sealed: bool


@pytest.fixture(params=["sealed", "edited after sealing"])
def stack(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Stack]:
    built = make_capsule(
        tmp_path / "build",
        calls=[call("mc-001")],
        inputs={"application.json": b'{"applicant_ref": "sha256:abc"}'},
        facet=valid_facet(),
        # inside the period of ``export-examiner iso42001``, which refuses an empty one
        extra_manifest={"created_at": "2026-06-01T00:00:00+00:00"},
        seal=False,
        bind=False,
    )
    # the files ``export-evidence`` requires, so that it exports instead of refusing
    for name in ("env.lock", "trace.jsonl", "tool-calls.jsonl", "assets.jsonl"):
        (built / name).touch()
    (built / "redaction-proof.json").write_text(
        '{"proof_id": "p", "chain_hash": "' + "0" * 64 + '",'
        ' "findings_count": {"total": 0}, "scanner": {"name": "s"}}'
    )
    work = tmp_path / "build" / ".seal-work"
    seal_in_place(built, work)
    base = tmp_path / "data" / "capsules"
    base.mkdir(parents=True)
    cap = base / built.name
    shutil.move(built, cap)
    if request.param != "sealed":
        (cap / "inputs" / "application.json").write_bytes(b"{}")
    log = work / "merkle.db"
    home = tmp_path / "home"
    home.mkdir()
    (home / "novaseal.yaml").write_text(
        f"profile: local\nkey_path: {work / 'seal.key'}\ncert_path: {work / 'seal.crt'}\n"
        f"merkle_db: {log}\ntsa_url: ''\n"
    )
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(base))
    out = tmp_path / "out"
    out.mkdir()
    doc = tmp_path / "doc.json"
    doc.write_text("{}")
    catalog = tmp_path / "catalog.json"
    catalog.write_text('[{"control_id": "A.1"}]')
    key = tmp_path / "ed25519.pem"
    key.write_bytes(
        Ed25519PrivateKey.generate().private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    monkeypatch.chdir(tmp_path)
    writer = MerkleLog(log)
    writer.append({"note": "committed to the WAL only"})
    try:
        yield Stack(cap, built.name, base, out, doc, log, catalog, key, request.param == "sealed")
    finally:
        writer.close()


def _tree(root: Path) -> dict[str, tuple[int, str]]:
    """``name -> (mtime_ns, digest)`` of *root* and everything under it."""
    found = {}
    for path in [root, *sorted(root.rglob("*"))]:
        info = os.lstat(path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "dir"
        found[path.relative_to(root).as_posix()] = (info.st_mtime_ns, digest)
    return found


def _protected(stack: Stack) -> tuple[dict[str, tuple[int, str]], ...]:
    return _tree(stack.cap), _tree(stack.log.parent)


@pytest.mark.parametrize("command", sorted(COMMANDS))
def test_a_command_leaves_the_capsule_and_log_as_they_were(command: str, stack: Stack) -> None:
    values = {
        "cap": stack.cap,
        "run": stack.run,
        "base": stack.base,
        "data": stack.base.parent,
        "out": stack.out,
        "doc": stack.doc,
        "log": stack.log,
        "catalog": stack.catalog,
        "key": stack.key,
    }
    arguments, expected = COMMANDS[command]
    argv = [*command.split(), *(part.format(**values) for part in arguments.split())]
    before = _protected(stack)

    result = CliRunner().invoke(app, argv)

    print(f"EXIT {command}: {result.exit_code} {result.output[-300:]!r}")
    assert _protected(stack) == before
    if stack.sealed:
        assert result.exit_code == expected, result.output


def test_every_server_route_leaves_the_capsule_and_log_as_they_were(
    stack: Stack, tmp_path: Path
) -> None:
    server = create_app(
        token=TOKEN, capsule_dir=stack.base, db_path=tmp_path / "registry.db", static_dir=None
    )
    # Router routes too: recent FastAPI does not list them in ``app.routes``.
    calls = sorted(
        (method, info.path)
        for info in iter_routes(server)
        for method in info.methods
        if (method == "GET" and any(name in info.path for name in _IDS))
        or (method in ("GET", "POST") and _NAMES.search(info.path))
    )
    assert ("POST", "/api/runs/{run_id}/verify") in calls
    # One from a router: a sweep that lists only the app's own routes fails here.
    assert ("POST", "/api/evidence/cart/export") in calls
    choices = {"{kind}": sorted(EXPORT_KINDS), "{report_id}": sorted(REPORTS)}
    item = {"kind": "run", "ref": stack.run, "added_at": "2027-01-02T10:00:00Z"}
    body = {"run_id": stack.run, "capsule_id": stack.run, "capsule_path": str(stack.cap)}
    body |= {"items": [item], "confirmed": True}  # what the evidence cart routes take
    before = _protected(stack)

    changed = []
    client = TestClient(server, raise_server_exceptions=False)
    requests = []
    for method, path in calls:
        urls = [path.replace("{filepath:path}", "capsule.yaml")]
        for name in _IDS:
            urls = [url.replace(name, stack.run) for url in urls]
        for name, values in choices.items():
            if name in path:
                urls = [url.replace(name, value) for url in urls for value in values]
        requests += [(method, re.sub(r"\{[^}]+\}", "x", url)) for url in urls]
    for method, path in requests:
        response = client.request(
            method,
            path,
            headers=HEADERS,
            params={"run_id": stack.run} if method == "GET" else None,
            json=body if method == "POST" else None,
        )
        print(f"ROUTE {method} {path}: {response.status_code}")
        after = _protected(stack)
        if after != before:
            changed.append(f"{method} {path}")
            before = after

    assert changed == []

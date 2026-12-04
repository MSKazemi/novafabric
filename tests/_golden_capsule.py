"""Golden-capsule compatibility fixtures (#225): shared by the tests and the generator.

A *golden capsule* is a sealed EvidenceLab capsule pair that an earlier NovaFabric wrote and
that is committed under ``tests/fixtures/golden-capsule/<label>-evidence-lab/``. ``<label>`` is a
release tag (``v0.109.0``) only when a released package wrote the capsules; a build between
releases is labelled by its ``git describe`` string. The tests run the
CURRENT ``nova`` against those bytes, so a change that stops today's code from validating,
verifying or diffing evidence an earlier release produced fails CI. The CI job regenerates
fresh capsules on every run as well; that proves capture works, not that old evidence still
reads.

Everything here is a harness-local diagnostic (``MANIFEST.json``, ``expected/*.json``), not a
NovaFabric portable format: only Run Capsule and Evidence Bundle are.

``python tests/_golden_capsule.py finalize <dir> --nova <bin> ...`` is called by
``scripts/gen_golden_capsule.sh``; nothing else writes a fixture.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

FIXTURE_ROOT = Path(__file__).resolve().parent / "fixtures" / "golden-capsule"
MANIFEST = "MANIFEST.json"
FIXED_HOSTNAME = "golden-fixture"
RUNS = ("unsafe", "corrected")
CA = "trust/local-seal-ca.crt"
OTHER_CA = "trust/other-local-ca.crt"

# The `nova verify --json` keys a golden file pins. Prose fields (`identity_statement`,
# `log_notes`) are left out on purpose: rewording an explanation is not a compatibility break.
VERIFY_KEYS = (
    "valid",
    "sealed",
    "capsule",
    "manifest_file",
    "pae_encoding",
    "signing_intent",
    "signature_ok",
    "capsule_binding_ok",
    "capsule_id_ok",
    "binding_errors",
    "errors",
    "ca_chain_checked",
    "ca_chain_ok",
    "identity_trust",
    "local_seal_identity",
    "signer_subject",
    "log_inclusion",
    "log_integrity_ok",
    "timestamp_present",
    "timestamp_trust",
    "unsealed_manifests",
    "unsealed_refs",
)


# Warn this long before the pinned signing chain expires: `nova verify --ca-bundle` checks the
# chain at the current time, so a fixture stops verifying the day its leaf certificate expires.
EXPIRY_NOTICE = timedelta(days=365)
RELEASE_LABEL = re.compile(r"^v\d+\.\d+\.\d+$")


class GoldenFixtureError(Exception):
    """A golden fixture is missing, malformed, or would leak machine details."""


def fixture_dirs(root: Path = FIXTURE_ROOT) -> list[Path]:
    """Every committed fixture version, oldest name first."""
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if (p / MANIFEST).is_file())


def hostname_hash(name: str) -> str:
    """``env.lock``'s ``host.hostname`` for *name*: ``sha256:`` + the first 16 hex digits."""
    return "sha256:" + hashlib.sha256(name.encode()).hexdigest()[:16]


def empty_dirs(fixture: Path) -> list[str]:
    """Directories under *fixture* that hold nothing, by POSIX relative path.

    Git stores files, not directories, so these vanish from every clone. A v0.109.0 capsule
    always has ``inputs/`` (empty when the run read no declared input) and ``nova validate``
    requires it, so ``MANIFEST.json`` records them and :func:`materialise` puts them back.
    """
    return sorted(
        p.relative_to(fixture).as_posix()
        for p in fixture.rglob("*")
        if p.is_dir() and not any(p.iterdir())
    )


def materialise(fixture: Path, dest: Path) -> Path:
    """Copy *fixture* to *dest* as its generator wrote it: committed files plus empty dirs.

    Only directories the manifest names are created, and only where nothing is in the way, so a
    missing FILE still fails (``test_fixture_files_match_their_manifest``) instead of being
    papered over.
    """
    shutil.copytree(fixture, dest, symlinks=True)
    for rel in json.loads((fixture / MANIFEST).read_text()).get("empty_dirs", []):
        target = dest / rel
        if target.exists() and not target.is_dir():
            raise GoldenFixtureError(f"{fixture.name}: empty dir {rel} is a file in the checkout")
        target.mkdir(parents=True, exist_ok=True)
    return dest


def utcnow() -> datetime:
    """The clock the expiry check reads; tests replace it with ``monkeypatch``."""
    return datetime.now(UTC)


def signing_chain_not_after(fixture: Path) -> datetime:
    """Earliest ``notAfter`` of the pinned CA and every run's DSSE signer certificate."""
    from cryptography import x509  # local: only the expiry check needs it

    certs = [x509.load_pem_x509_certificate((fixture / CA).read_bytes())]
    for run in RUNS:
        envelope = json.loads((fixture / run / ".seal" / "manifest.dsse").read_text())
        for sig in envelope["signatures"]:
            certs.append(x509.load_der_x509_certificate(base64.b64decode(sig["cert"])))
    return min(c.not_valid_after_utc for c in certs)


def expiry_notice_from(not_after: datetime) -> datetime:
    """When the expiry check starts failing: one year before *not_after*."""
    return not_after - EXPIRY_NOTICE


def expiry_problem(name: str, not_after: datetime, now: datetime) -> str | None:
    """The message to fail with once *now* is within a year of *not_after*, else ``None``."""
    if now < expiry_notice_from(not_after):
        return None
    return (
        f"golden fixture {name} signing cert expires {not_after.date().isoformat()}: "
        "add a new fixture directory (never rewrite this one)"
    )


def fixture_expiry_problem(fixture: Path) -> str | None:
    """:func:`expiry_problem` for a committed fixture, at :func:`utcnow` (looked up per call)."""
    return expiry_problem(fixture.name, signing_chain_not_after(fixture), utcnow())


def file_digests(fixture: Path) -> dict[str, str]:
    """``sha256:<hex>`` of every file in *fixture* except the manifest, by POSIX relative path."""
    out: dict[str, str] = {}
    for path in sorted(fixture.rglob("*")):
        if path.is_file() and path.name != MANIFEST:
            rel = path.relative_to(fixture).as_posix()
            out[rel] = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def isolated_env(home: Path, bin_dir: Path) -> dict[str, str]:
    """A minimal environment: nothing from the caller's shell reaches ``nova``."""
    return {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(home),
        "LANG": "C.UTF-8",
        "TZ": "UTC",
        "NOVAFABRIC_AUDIT_LOG_PATH": str(home / "audit.log"),
    }


def run_nova(nova: Path, args: list[str], home: Path) -> subprocess.CompletedProcess[str]:
    home.mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        [str(nova), *args],
        capture_output=True,
        text=True,
        env=isolated_env(home, nova.parent),
        cwd=home,
        timeout=300,
        check=False,
    )


def _json_out(done: subprocess.CompletedProcess[str], what: str) -> dict[str, Any]:
    try:
        data = json.loads(done.stdout)
    except json.JSONDecodeError as exc:
        raise GoldenFixtureError(
            f"{what}: stdout is not JSON (exit {done.returncode}): "
            f"{done.stdout[-500:]!r} {done.stderr[-500:]!r}"
        ) from exc
    if not isinstance(data, dict):
        raise GoldenFixtureError(f"{what}: expected a JSON object, got {type(data).__name__}")
    return data


def verify(nova: Path, capsule: Path, home: Path, ca: Path | None) -> tuple[int, dict[str, Any]]:
    args = ["verify", "--json"]
    if ca is not None:
        args += ["--ca-bundle", str(ca)]
    done = run_nova(nova, [*args, str(capsule)], home)
    return done.returncode, _json_out(done, f"nova verify {capsule.name}")


def diff(nova: Path, a: Path, b: Path, home: Path) -> tuple[int, dict[str, Any]]:
    done = run_nova(nova, ["diff", "--json", str(a), str(b)], home)
    return done.returncode, _json_out(done, "nova diff")


def pick_verify(report: dict[str, Any]) -> dict[str, Any]:
    missing = [k for k in VERIFY_KEYS if k not in report]
    if missing:
        raise GoldenFixtureError(f"nova verify --json lacks pinned keys: {missing}")
    return {k: report[k] for k in VERIFY_KEYS}


def superset_mismatches(expected: Any, actual: Any, path: str = "$") -> list[str]:
    """Where *actual* fails to carry *expected*.

    Dicts: every expected key must be present with a matching value; extra keys are allowed,
    because an additive optional field is not a compatibility break. Lists must match in
    length and element by element. Scalars must be equal, type included (``1`` is not ``True``).
    """
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return [f"{path}: expected an object, got {type(actual).__name__}"]
        out: list[str] = []
        for key, value in expected.items():
            if key not in actual:
                out.append(f"{path}.{key}: missing")
            else:
                out += superset_mismatches(value, actual[key], f"{path}.{key}")
        return out
    if isinstance(expected, list):
        if not isinstance(actual, list) or len(actual) != len(expected):
            return [f"{path}: expected {expected!r}, got {actual!r}"]
        out = []
        for i, (e, a) in enumerate(zip(expected, actual, strict=True)):
            out += superset_mismatches(e, a, f"{path}[{i}]")
        return out
    if type(expected) is not type(actual) or expected != actual:
        return [f"{path}: expected {expected!r}, got {actual!r}"]
    return []


def leak_hits(fixture: Path, forbidden: list[str]) -> list[str]:
    """``<file>: <needle>`` for every forbidden string, or private-key marker, in *fixture*."""
    needles = [s for s in forbidden if s] + ["PRIVATE KEY"]
    hits: list[str] = []
    for path in sorted(fixture.rglob("*")):
        if not path.is_file():
            continue
        text = path.read_bytes().decode("utf-8", errors="replace")
        hits += [f"{path.relative_to(fixture)}: {n!r}" for n in needles if n in text]
    return hits


def _run_id(capsule: Path) -> str:
    for line in (capsule / "capsule.yaml").read_text().splitlines():
        if line.startswith("run_id:"):
            return line.split(":", 1)[1].strip()
    raise GoldenFixtureError(f"{capsule}/capsule.yaml has no run_id")


def _manifest_field(capsule: Path, key: str) -> str:
    for line in (capsule / "capsule.yaml").read_text().splitlines():
        if line.startswith(f"{key}:"):
            return line.split(":", 1)[1].strip().strip("'\"")
    raise GoldenFixtureError(f"{capsule}/capsule.yaml has no {key}")


def finalize(
    fixture: Path, nova: Path, work: Path, source: dict[str, Any], label: str, forbid: list[str]
) -> None:
    """Write ``expected/`` and ``MANIFEST.json`` for a freshly copied fixture, then leak-scan it.

    *nova* is TODAY's build (the reference), not the one that wrote the capsules: ``expected/``
    records what the current verifier and diff report for those old bytes.
    """
    if fixture.name != f"{label}-evidence-lab":
        raise GoldenFixtureError(f"{fixture.name}: directory name does not match label {label}")
    if RELEASE_LABEL.match(label) and (
        source["capsules_written_by"]["origin"] != "pypi"
        or f"v{source['capsules_written_by']['novafabric']}" != label
    ):
        raise GoldenFixtureError(f"{label} is a release label, but no released package wrote it")
    for name in (*RUNS, CA, OTHER_CA):
        if not (fixture / name).exists():
            raise GoldenFixtureError(f"{fixture}: {name} is missing")
    expected = fixture / "expected"
    expected.mkdir(exist_ok=True)
    for run in RUNS:
        code, report = verify(nova, fixture / run, work / f"verify-{run}", fixture / CA)
        if code != 0 or report.get("valid") is not True:
            raise GoldenFixtureError(f"fresh {run} capsule does not verify (exit {code})")
        (expected / f"verify-{run}.json").write_text(
            json.dumps(pick_verify(report), indent=2) + "\n"
        )
    code, report = diff(nova, fixture / "unsafe", fixture / "corrected", work / "diff")
    if code != 0 or report.get("has_changes") is not True:
        raise GoldenFixtureError(f"nova diff of the fresh pair: exit {code}, has_changes != true")
    (expected / "diff.json").write_text(json.dumps(report, indent=2) + "\n")

    hits = leak_hits(fixture, forbid)
    if hits:
        raise GoldenFixtureError("machine details in the fixture: " + "; ".join(hits))

    unsafe = fixture / "unsafe"
    written = _manifest_field(unsafe, "novafabric_version")
    if written != source["capsules_written_by"]["novafabric"]:
        raise GoldenFixtureError(
            f"capsule.yaml says novafabric {written}, the writer venv had "
            f"{source['capsules_written_by']['novafabric']}"
        )
    not_after = signing_chain_not_after(fixture)
    manifest = {
        "about": "harness-local diagnostic for #225, not a NovaFabric portable format",
        "generator": "scripts/gen_golden_capsule.sh",
        "scenario": "service-incident-v1",
        "profile": "signed-offline",
        "hostname": FIXED_HOSTNAME,
        "label": label,
        "novafabric_version": _manifest_field(unsafe, "novafabric_version"),
        "capsule_schema_version": _manifest_field(unsafe, "schema_version"),
        "captured_at": _manifest_field(unsafe, "created_at"),
        "source": source,
        "runs": {run: _run_id(fixture / run) for run in RUNS},
        "signing_cert_not_after": not_after.isoformat(),
        "expiry_notice_from": expiry_notice_from(not_after).isoformat(),
        "files": file_digests(fixture),
        "empty_dirs": empty_dirs(fixture),
    }
    (fixture / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Golden-capsule fixture tooling (#225).")
    sub = parser.add_subparsers(dest="cmd", required=True)
    fin = sub.add_parser("finalize", help="write expected/ and MANIFEST.json, then leak-scan")
    fin.add_argument("fixture", type=Path)
    fin.add_argument("--nova", type=Path, required=True)
    fin.add_argument("--work", type=Path, required=True)
    fin.add_argument("--label", required=True)
    fin.add_argument("--writer-origin", choices=("pypi", "tree"), required=True)
    fin.add_argument("--writer-version", required=True)
    fin.add_argument("--writer-wheel", required=True)
    fin.add_argument("--writer-wheel-sha256", required=True)
    fin.add_argument("--harness-tree", required=True)
    fin.add_argument("--harness-dirty", action="store_true")
    fin.add_argument("--reference-describe", required=True)
    fin.add_argument("--reference-src-tree", required=True)
    fin.add_argument("--reference-src-dirty", action="store_true")
    fin.add_argument("--python", required=True)
    fin.add_argument("--forbid", action="append", default=[])
    args = parser.parse_args(argv)
    source = {
        "capsules_written_by": {
            "novafabric": args.writer_version,
            "origin": args.writer_origin,
            "wheel": args.writer_wheel,
            "wheel_sha256": args.writer_wheel_sha256,
        },
        "harness": {
            "path": "examples/evidence_lab",
            "git_tree": args.harness_tree,
            "dirty": args.harness_dirty,
        },
        "expected_written_by": {
            "describe": args.reference_describe,
            "src_git_tree": args.reference_src_tree,
            "dirty": args.reference_src_dirty,
        },
        "python": args.python,
    }
    try:
        finalize(args.fixture, args.nova, args.work, source, args.label, args.forbid)
    except GoldenFixtureError as exc:
        sys.stderr.write(f"gen_golden_capsule: {exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

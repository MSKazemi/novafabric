#!/usr/bin/env python3
"""Run the seeded fault corpus of the OTLP trace import and print what happened, as JSON.

    uv run python scripts/otlp_seeded_corpus.py
    uv run python scripts/otlp_seeded_corpus.py --out report.json

The corpus is ``tests/fixtures/otlp_seeded_faults/manifest.json``: one damaged or hostile
export per case, with the verdict written by hand. Each case is imported into a capsule in a
temporary directory (a case with ``max_bytes`` from a file, under that size limit), with no
network and no NovaFabric setting of the caller. A case passes when the capsule says what the
manifest says and no file that already existed changed. The report holds
versions, SHA-256 hashes of the manifest, inputs, mapping outputs and recorded producer exports,
the importer's limits and the counts. It holds no time, id or path of the
run, so two runs of one commit on one Python print the same bytes. A producer without a
recorded export is ``NOT_RUN``, with the reason. Exit: 0 when every case does what the
manifest says (a case with a ``limit`` is expected to differ), else 1.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import hashlib
import json
import os
import platform
import socket
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from novafabric import __version__
from novafabric._bounded_yaml import safe_load_capsule
from novafabric._capsule_version import CAPSULE_SCHEMA_VERSION
from novafabric.otel import content_gate, genai_emitter, genai_ingest

REPO = Path(__file__).resolve().parent.parent
FIXTURES = REPO / "tests" / "fixtures" / "otlp"
MANIFEST = REPO / "tests" / "fixtures" / "otlp_seeded_faults" / "manifest.json"
#: A file outside every capsule. A case refers to it; its text must reach no capsule.
OUTSIDE_FILE = "outside.txt"
OUTSIDE_TEXT = "SEEDED-OUTSIDE-FILE-CONTENT"
#: Fixed, so that the digests of withheld content are the same in every run. Not a secret.
DIGEST_KEY = hashlib.sha256(b"novafabric-seeded-" + b"corpus").digest()
#: NovaFabric's own state under the temporary directory: not part of any capsule.
_STATE = "home"


class NetworkUsed(RuntimeError):
    """A case tried to open a network connection."""


def _in_order(value: Any) -> list[Any]:
    """A set of the imported result, sorted so that the digest is the same on every run."""
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    raise TypeError(f"not JSON serializable: {type(value).__name__}")


def sha256_json(value: Any) -> str:
    text = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=_in_order
    )
    return hashlib.sha256(text.encode()).hexdigest()


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@contextlib.contextmanager
def sandbox(root: Path) -> Iterator[Path]:
    """Run the body with *root* as home and working directory, and without a network."""

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise NetworkUsed("the corpus runs offline")

    home = root / _STATE
    home.mkdir(parents=True, exist_ok=True)
    (root / OUTSIDE_FILE).write_text(OUTSIDE_TEXT, encoding="utf-8")
    saved, cwd = dict(os.environ), Path.cwd()
    connects = socket.socket.connect, socket.socket.connect_ex
    for name in [n for n in os.environ if n.startswith(("NOVAFABRIC_", "NOVA_", "XDG_"))]:
        del os.environ[name]
    os.environ.update(HOME=str(home), NOVAFABRIC_HOME=str(home / "nova"))
    socket.socket.connect = socket.socket.connect_ex = refuse  # type: ignore[assignment]
    try:
        os.chdir(root)
        yield root
    finally:
        os.chdir(cwd)
        socket.socket.connect, socket.socket.connect_ex = connects  # type: ignore[method-assign]
        os.environ.clear()
        os.environ.update(saved)


def _files(root: Path) -> dict[Path, str]:
    """Every file under *root* outside NovaFabric's state, with its hash."""
    return {
        path: sha256_file(path)
        for path in root.rglob("*")
        if path.is_file() and path.relative_to(root).parts[0] != _STATE
    }


def _jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _observe(
    capsule: Path, result: genai_ingest.GenAIIngestResult, expected: dict[str, Any]
) -> dict[str, Any]:
    """What the capsule says, under the names the manifest's expectation uses."""
    manifest = safe_load_capsule((capsule / "capsule.yaml").read_text(encoding="utf-8"))
    metadata = manifest["metadata"]
    models = _jsonl(capsule / "model-calls.jsonl")
    stored = b"".join(p.read_bytes() for p in sorted(capsule.rglob("*")) if p.is_file())
    reasons = metadata.get("otlp.status_reasons", "")
    return {
        "status": manifest["status"],
        "status_reasons": reasons.split(",") if reasons else [],
        "records": {"model": len(models), "tool": len(_jsonl(capsule / "tool-calls.jsonl"))},
        "metadata": {key: metadata.get(key) for key in expected.get("metadata", {})},
        # The expected strings that are absent, so that a match means none is stored.
        "not_stored": [s for s in expected.get("not_stored", []) if s.encode() not in stored],
        "model_times": [[m.get("started_at"), m.get("finished_at")] for m in models],
        "withheld": [k for k in expected.get("withheld", []) if k in result.withheld_keys],
    }


def run_case(case: dict[str, Any], root: Path) -> dict[str, Any]:
    """Import one case under *root* (inside :func:`sandbox`) and compare with its verdict."""
    expected = case["expected"]
    # Deep, so that an id or a name of "../../x" would still land under root.
    base = root / "a" / "b" / "c" / "capsules"
    export = None
    if "max_bytes" in case:  # the export arrives as a file, read under this limit
        export = root / f"{case['id']}.export.json"
        export.write_text(json.dumps(case["input"]), encoding="utf-8")
    before = _files(root)
    output_hash = None
    try:
        payload = case["input"]
        if export:
            data = genai_ingest.read_otlp_export(export, max_bytes=case["max_bytes"])
            payload = json.loads(data)
        result = genai_ingest.ingest_otlp_json(
            payload, content="digest", digest_key=DIGEST_KEY
        )
        capsule, _ = genai_ingest.write_ingest_capsule_finalized(result, base)
        output_hash = sha256_json(dataclasses.asdict(result))
        observed = _observe(capsule, result, expected)
    except (genai_ingest.OTLPIngestError, NetworkUsed) as exc:
        capsule = None
        observed = {"status": f"refused: {type(exc).__name__}: {exc}"}
    after = _files(root)
    mismatches = [
        f"{key}: expected {want!r}, got {observed.get(key)!r}"
        for key, want in expected.items()
        if observed.get(key) != want
    ]
    if any(after.get(path) != digest for path, digest in before.items()):
        mismatches.append("an existing file changed or was removed")
    if any(capsule is None or capsule not in path.parents for path in after.keys() - before):
        mismatches.append("a file was written outside the new capsule")
    limit = case.get("limit")
    if limit:
        verdict = "KNOWN_LIMIT" if mismatches else "FAIL"  # a limit that is gone is stale
    else:
        verdict = "FAIL" if mismatches else "PASS"
    return {
        "id": case["id"],
        "group": case["group"],
        "input_sha256": sha256_json(case["input"]),
        "output_sha256": output_hash,
        "result": verdict,
        "falsely_successful": expected["status"] != "success" and observed["status"] == "success",
        "mismatches": mismatches,
        **({"limit": limit} if limit else {}),
    }


def run_released(entry: dict[str, Any]) -> dict[str, Any]:
    """Hash what the importer makes of a producer's recorded export, or say why not."""
    named = {"name": entry["name"], "version": entry["version"]}
    if not entry["fixtures"]:
        return {**named, "status": "NOT_RUN", "reason": entry["not_run_reason"]}
    exports = []
    for name in entry["fixtures"]:
        path = FIXTURES / name
        try:
            if path.suffix == ".pb":
                result = genai_ingest.ingest_otlp_protobuf(
                    path.read_bytes(), content="digest", digest_key=DIGEST_KEY
                )
            else:
                result = genai_ingest.ingest_otlp_json(
                    json.loads(path.read_bytes()), content="digest", digest_key=DIGEST_KEY
                )
        except genai_ingest.OTLPIngestError as exc:  # e.g. the 'otlp' extra is absent
            return {**named, "status": "NOT_RUN", "reason": f"{name}: {exc}"}
        exports.append({
            "fixture": name,
            "input_sha256": sha256_file(path),
            "output_sha256": sha256_json(dataclasses.asdict(result)),
            "status_reasons": result.status_reasons,
        })
    return {**named, "status": "RUN", "exports": exports}


def _git(*args: str) -> str | None:
    try:
        done = subprocess.run(
            ["git", *args], cwd=REPO, capture_output=True, text=True, check=True
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return done.stdout.strip()


def run(manifest: dict[str, Any]) -> dict[str, Any]:
    """The report of *manifest*: every case in one directory, so later ones meet earlier ones."""
    changed = _git("status", "--porcelain", "--untracked-files=no")
    source = {"commit": _git("rev-parse", "HEAD"), "tracked_files_changed": bool(changed)}
    with tempfile.TemporaryDirectory(prefix="otlp-seeded-") as tmp, sandbox(Path(tmp)) as root:
        cases = [run_case(case, root) for case in manifest["cases"]]
        released = [run_released(entry) for entry in manifest["released_implementations"]]
    covered = manifest["covered_elsewhere"]
    results = [case["result"] for case in cases]
    return {
        "corpus": manifest["corpus"],
        "corpus_version": manifest["version"],
        "source": source,
        "versions": {
            "novafabric": __version__,
            "otlp_mapping": genai_emitter.MAPPING_VERSION,
            "semconv": genai_ingest.SEMCONV_VERSION,
            "capsule_schema": CAPSULE_SCHEMA_VERSION,
            "python": platform.python_version(),
        },
        "hashes": {"manifest": sha256_file(MANIFEST), "runner": sha256_file(Path(__file__))},
        "limits": {
            "route_body_bytes": genai_ingest.MAX_OTLP_TRACES_BYTES,
            "value_depth": genai_ingest.MAX_VALUE_DEPTH,
            "name_chars_kept": content_gate.MAX_NAME_CHARS,
            "split_traces": genai_ingest.MAX_SPLIT_TRACES,
            "producers_listed": genai_ingest.MAX_PRODUCERS,
            "python_import_bytes": genai_ingest.MAX_OTLP_TRACES_BYTES,
            "spans": "no limit",
            "dropped_keys_listed": genai_ingest.MAX_DROPPED_KEYS,
        },
        "cases": cases,
        "released_implementations": released,
        "covered_elsewhere": {
            "note": "NOT run here: pytest runs these (scripts/otlp_corpus_report.py).",
            "tests": len(covered),
            "known_limits": [c["test"] for c in covered if c.get("known_limit")],
        },
        "summary": {
            "cases": len(cases),
            "passed": results.count("PASS"),
            "failures": results.count("FAIL"),
            "known_limits": results.count("KNOWN_LIMIT"),
            "falsely_successful": sum(case["falsely_successful"] for case in cases),
            "released_not_run": sum(r["status"] == "NOT_RUN" for r in released),
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--out", type=Path, help="also write the report to this file")
    args = parser.parse_args(argv)
    out = args.out.resolve() if args.out else None
    report = run(json.loads(MANIFEST.read_text(encoding="utf-8")))
    text = json.dumps(report, indent=2) + "\n"
    print(text, end="")
    if out:
        out.write_text(text, encoding="utf-8")
    return 1 if report["summary"]["failures"] else 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Kit-authored synthetic capsules. NovaFabric is used only to *sign* them.

Every file, its digest and the expected-event ledger come from this module with the
standard library, so the evidence under test is not the product describing itself.
No model, tool, service or network is involved; every value is a placeholder.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import yaml

RUN = "01CHALLENGERUN"
STDOUT = "synthetic model-free run\n"


def jsonl(*records: dict[str, Any]) -> str:
    return "".join(json.dumps(record, sort_keys=True) + "\n" for record in records)


def model_call(call_id: str) -> dict[str, Any]:
    return {
        "model_call_id": call_id,
        "gen_ai.usage.input_tokens": 3,
        "gen_ai.request.messages": [{"role": "system", "content": "placeholder " * 6}],
        "gen_ai.response.choices": [{"message": {"role": "assistant", "content": "ok"}}],
    }


def files(*, tool_calls: int = 3, model_calls: int = 2) -> dict[str, str]:
    """The evidence files of a complete run (``capsule.yaml`` is added by ``write``)."""
    return {
        "assets.jsonl": "",
        "env.lock": "mode: deterministic\n",
        "replay.yaml": "mode: forensic\n",
        "trace.jsonl": jsonl({"span_id": "s1", "status": "ok"}),
        "model-calls.jsonl": jsonl(*(model_call(f"m{n}") for n in range(1, model_calls + 1))),
        "tool-calls.jsonl": jsonl(*({"tool_call_id": f"t{n}"} for n in range(1, tool_calls + 1))),
        "outputs/stdout.txt": STDOUT,
        "redaction-proof.json": json.dumps(
            {
                "schema_version": "0.1.0",
                "proof_id": "01CHALLENGEPROOF",
                "capsule_run_id": RUN,
                "created_at": "2026-01-01T00:00:00Z",
                "scanner": {"name": "synthetic", "version": "0", "engine": "none"},
                "packs": [],
                "bytes_scanned": 0,
                "bytes_redacted": 0,
                "chain_hash": "sha256:" + hashlib.sha256(b"synthetic proof").hexdigest(),
                "findings_count": {"total": 0, "by_severity": {}},
                "findings": [],
                "targets": [{"ref": "trace.jsonl", "skipped": False}],
            }
        ),
    }


def manifest(*, tool_calls: int = 3, model_calls: int = 2, **extra: Any) -> dict[str, Any]:
    return {
        "run_id": RUN,
        "status": "success",
        "novafabric_version": "0.112.0",
        "duration_ms": 10,
        "model_call_count": model_calls,
        "tool_call_count": tool_calls,
        **extra,
    }


def digests(capsule: Path) -> dict[str, dict[str, Any]]:
    """``{rel: {sha256, size_bytes}}`` of every evidence file, computed here."""
    out: dict[str, dict[str, Any]] = {}
    for path in sorted(capsule.rglob("*")):
        rel = path.relative_to(capsule).as_posix()
        if not path.is_file() or rel == "capsule.yaml" or rel.startswith(".seal/"):
            continue
        data = path.read_bytes()
        out[rel] = {
            "sha256": "sha256:" + hashlib.sha256(data).hexdigest(),
            "size_bytes": len(data),
        }
    return out


def write(capsule: Path, content: dict[str, str], fields: dict[str, Any]) -> dict[str, Any]:
    """Write an unsealed capsule and return the manifest written."""
    capsule.mkdir(parents=True)
    for rel, text in content.items():
        target = capsule / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    written = {**fields, "evidence_digests": digests(capsule)}
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(written))
    return written


def seal(capsule: Path, written: dict[str, Any]) -> None:
    """Sign with the product's local sealer (``NOVAFABRIC_HOME`` must be set up)."""
    from novafabric.capture.finalize import seal_capsule

    assert seal_capsule(capsule, written) is None
    assert (capsule / ".seal" / "manifest.dsse").is_file()

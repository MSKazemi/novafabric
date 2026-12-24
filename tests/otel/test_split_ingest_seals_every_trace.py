"""A split request serialises the package list once and still seals every trace.

``nova serve`` writes one capsule per trace (ADR-0344), and most of each ``env.lock`` is the
installed-package list, the same for all of them. Its serialised text is reused. What that
must not do: change a byte of ``env.lock``, serve the text of an earlier package list, or
leave any capsule unsealed or unverifiable.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.capture import env
from novafabric.cli.main import app
from novafabric.otel.genai_ingest import (
    ingest_otlp_json_by_trace,
    write_ingest_capsule_finalized,
)
from novafabric.trust.novaseal.local_identity import init_local_identity

TRACES = 8


def _export(traces: int) -> dict[str, Any]:
    spans = [
        {
            "name": "chat m",
            "traceId": f"{n:032x}",
            "spanId": f"{n:016x}",
            "startTimeUnixNano": "1700000000000000000",
            "endTimeUnixNano": "1700000001000000000",
            "attributes": [
                {"key": "gen_ai.operation.name", "value": {"stringValue": "chat"}},
                {"key": "gen_ai.request.model", "value": {"stringValue": "m"}},
            ],
        }
        for n in range(1, traces + 1)
    ]
    return {"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]}


def _lock() -> dict[str, Any]:
    return env.capture_environment("2026-01-01T00:00:00Z", "run")


def _verify(capsule: Path, root: Path) -> tuple[int, dict[str, Any]]:
    outcome = CliRunner().invoke(app, ["verify", "--json", "--ca-bundle", str(root), str(capsule)])
    assert outcome.exception is None or isinstance(outcome.exception, SystemExit)
    return outcome.exit_code, json.loads(outcome.stdout)


def test_env_lock_text_is_what_one_dump_would_write() -> None:
    lock = _lock()
    lock["python"]["installed_packages"].append(
        {"name": "long " * 40 + "é \U0001f600", "version": "1: {", "source": "pypi"}
    )
    lock["best_effort_reasons"] = [{"kind": "other", "detail": "two\nlines"}]
    before = copy.deepcopy(lock)

    first = env.dump_env_lock(lock)
    second = env.dump_env_lock(lock)

    assert first == second == yaml.dump(lock, allow_unicode=True)
    assert lock == before


def test_a_changed_package_list_is_not_served_from_the_earlier_one() -> None:
    lock = _lock()
    env.dump_env_lock(lock)

    lock["python"]["installed_packages"].append(
        {"name": "added-later", "version": "2.0", "source": "pypi"}
    )
    text = env.dump_env_lock(lock)

    assert "added-later" in text
    assert text == yaml.dump(lock, allow_unicode=True)


def test_every_split_trace_is_sealed_and_verifies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    identity = init_local_identity(tmp_path / "signer").paths
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(identity.config))
    monkeypatch.setattr(env, "_PYTHON_SECTION_CACHE", None)
    real_dump = yaml.dump
    package_dumps: list[int] = []

    def counting(data: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(data, dict) and "installed_packages" in (data.get("python") or {}):
            package_dumps.append(1)
        return real_dump(data, *args, **kwargs)

    monkeypatch.setattr(yaml, "dump", counting)

    capsules: list[Path] = []
    for result in ingest_otlp_json_by_trace(_export(TRACES), digest_key=b"k" * 32):
        capsule, finalized = write_ingest_capsule_finalized(result, tmp_path / "runs")
        assert finalized.sealed, finalized.unsealed_reason
        capsules.append(capsule)

    assert len(capsules) == TRACES
    assert len(package_dumps) == 1
    for capsule in capsules:
        text = (capsule / "env.lock").read_text(encoding="utf-8")
        assert text == real_dump(yaml.safe_load(text), allow_unicode=True)
        code, report = _verify(capsule, identity.ca_cert)
        assert code == 0, report
        assert report["valid"] is True
        assert report["identity_trust"] == "local-ca-pinned"

    # The reused text is inside each capsule's own seal: editing one breaks only that one.
    with (capsules[0] / "env.lock").open("a", encoding="utf-8") as fh:
        fh.write("edited: true\n")
    assert _verify(capsules[0], identity.ca_cert)[0] != 0
    assert _verify(capsules[1], identity.ca_cert)[0] == 0

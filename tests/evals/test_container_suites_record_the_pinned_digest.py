"""A container suite's result names the image digest the run was pinned to.

The five container suites returned the container's stdout as the EvalResult
unchanged, ``oci_digest`` included. An image cannot contain its own digest, so a
container prints ``""``: `nova eval run` then labelled a container run
``host-env`` and ``--output`` wrote a result that fails
``schemas/eval-result.schema.json`` (``^sha256:[a-f0-9]{64}$``). A stale digest
baked into the image was recorded as if it had run. One property over all five
implementations, asserted once.

A result naming another suite (a mis-tagged image) is refused the same way, so it
cannot be stored and compared as this suite's score.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from novafabric.evals.exceptions import EvalSuiteError
from novafabric.evals.result import EvalResult, Metric
from novafabric.evals.suites._container import parse_container_result
from novafabric.evals.suites.agent_bench import AgentBenchAdapter
from novafabric.evals.suites.gaia import GaiaAdapter
from novafabric.evals.suites.mmlu import MmluAdapter
from novafabric.evals.suites.swe_bench import SweBenchAdapter
from novafabric.evals.suites.truthful_qa import TruthfulQaAdapter
from novafabric.runners._docker import DockerRunner

_SUITES = [
    (GaiaAdapter, "GAIA"),
    (AgentBenchAdapter, "AGENTBENCH"),
    (MmluAdapter, "MMLU"),
    (SweBenchAdapter, "SWE_BENCH"),
    (TruthfulQaAdapter, "TRUTHFUL_QA"),
]

_PINNED = "sha256:" + "d" * 64
_OTHER = "sha256:" + "e" * 64


def _result_json(oci_digest: str, suite_id: str) -> bytes:
    return EvalResult(
        suite_id=suite_id,
        suite_version="1",
        oci_digest=oci_digest,
        run_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        capsule_id="c",
        passed=True,
        metrics=[Metric(name="m", value=1.0, unit="score", threshold=0.5, passed=True)],
    ).model_dump_json().encode()


def _run(
    adapter_cls: Any,
    var: str,
    tmp_path: Path,
    mp: pytest.MonkeyPatch,
    out: str,
    suite_id: str | None = None,
) -> Any:
    mp.setenv(f"NOVAFABRIC_{var}_OCI_IMAGE", "registry.example.com/eval:test")
    mp.setenv(f"NOVAFABRIC_{var}_OCI_DIGEST", _PINNED)
    reported = adapter_cls().suite_id() if suite_id is None else suite_id
    with patch.object(
        DockerRunner,
        "run_eval_container",
        return_value=(0, _result_json(out, reported), b""),
    ):
        return adapter_cls().run(tmp_path, {})


@pytest.mark.parametrize(("adapter_cls", "var"), _SUITES)
def test_an_empty_container_digest_is_filled_with_the_pinned_one(
    adapter_cls: Any, var: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _run(adapter_cls, var, tmp_path, monkeypatch, out="")
    assert result.oci_digest == _PINNED
    # Nothing else the container reported is changed.
    assert (result.suite_id, result.capsule_id, result.passed) == (
        adapter_cls().suite_id(),
        "c",
        True,
    )
    assert [m.name for m in result.metrics] == ["m"]


@pytest.mark.parametrize(("adapter_cls", "var"), _SUITES)
def test_a_matching_container_digest_is_kept(
    adapter_cls: Any, var: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _run(adapter_cls, var, tmp_path, monkeypatch, out=_PINNED)
    assert result.oci_digest == _PINNED


@pytest.mark.parametrize(("adapter_cls", "var"), _SUITES)
def test_a_different_container_digest_is_refused(
    adapter_cls: Any, var: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(EvalSuiteError) as info:
        _run(adapter_cls, var, tmp_path, monkeypatch, out=_OTHER)
    message = str(info.value)
    assert adapter_cls().suite_id() in message
    assert _OTHER in message
    assert _PINNED in message


def test_unparseable_stdout_is_still_an_eval_suite_error() -> None:
    with pytest.raises(EvalSuiteError, match="failed to parse EvalResult"):
        parse_container_result(suite_id="x-v1", stdout=b"not json", digest=_PINNED)



@pytest.mark.parametrize(("adapter_cls", "var"), _SUITES)
def test_a_result_naming_another_suite_is_refused(
    adapter_cls: Any, var: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(EvalSuiteError) as info:
        _run(adapter_cls, var, tmp_path, monkeypatch, out=_PINNED, suite_id="other-suite-v1")
    message = str(info.value)
    assert adapter_cls().suite_id() in message
    assert "'other-suite-v1'" in message


@pytest.mark.parametrize(("adapter_cls", "var"), _SUITES)
def test_an_empty_suite_id_is_refused_not_filled_in(
    adapter_cls: Any, var: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Unlike oci_digest, a container knows which suite it runs: an empty
    # suite_id is a wrong one, not a gap to fill.
    with pytest.raises(EvalSuiteError, match="reported suite_id ''"):
        _run(adapter_cls, var, tmp_path, monkeypatch, out="", suite_id="")


def test_the_suite_id_check_is_exact_not_a_prefix_or_case_match() -> None:
    for reported in ("gaia-v1 ", "GAIA-v1", "gaia-v10", "gaia"):
        with pytest.raises(EvalSuiteError, match="reported suite_id"):
            parse_container_result(
                suite_id="gaia-v1",
                stdout=_result_json(_PINNED, reported),
                digest=_PINNED,
            )


def test_a_matching_suite_id_and_digest_pass_through_unchanged() -> None:
    raw = _result_json(_PINNED, "gaia-v1")
    result = parse_container_result(suite_id="gaia-v1", stdout=raw, digest=_PINNED)
    assert result == EvalResult.model_validate_json(raw)

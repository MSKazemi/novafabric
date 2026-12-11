from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from novafabric.evals._loader import load_eval_suite
from novafabric.evals.exceptions import EvalSuiteError
from novafabric.evals.result import EvalResult, Metric


def _make_mock_adapter(suite_id: str) -> Any:
    """Build a mock adapter class whose instance passes isinstance(EvalSuiteAdapter)."""
    from novafabric.evals.adapter import EvalSuiteAdapter

    class _MockAdapter:
        def suite_id(self) -> str:
            return suite_id

        def version(self) -> str:
            return "0.1.0"

        def oci_digest(self) -> str:
            return ""

        def run(self, capsule_path: Path, config: dict[str, str]) -> EvalResult:
            return EvalResult(
                suite_id=suite_id,
                suite_version="0.1.0",
                oci_digest="",
                run_at=datetime.now(timezone.utc),
                capsule_id="test-capsule",
                passed=True,
                metrics=[Metric(name="ok", value=1.0, unit="score", threshold=1.0, passed=True)],
            )

    # Verify it actually satisfies the protocol at test-collection time
    assert isinstance(_MockAdapter(), EvalSuiteAdapter)
    return _MockAdapter


def test_load_eval_suite_finds_registered_adapter() -> None:
    mock_adapter_cls = _make_mock_adapter("test-suite-v1")
    mock_ep = MagicMock()
    mock_ep.load.return_value = mock_adapter_cls

    with patch("novafabric.evals._loader.entry_points", return_value=[mock_ep]):
        adapter = load_eval_suite("test-suite-v1")

    assert adapter.suite_id() == "test-suite-v1"


def test_load_eval_suite_raises_for_unknown_suite_id() -> None:
    with patch("novafabric.evals._loader.entry_points", return_value=[]):
        with pytest.raises(EvalSuiteError, match="test-suite-v999"):
            load_eval_suite("test-suite-v999")


def test_load_eval_suite_raises_if_loaded_object_does_not_conform() -> None:
    """An entry point that loads a plain object not conforming to EvalSuiteAdapter raises."""

    class _BadAdapter:
        # Missing required protocol methods
        def suite_id(self) -> str:
            return "bad-suite"

        # Missing: version(), oci_digest(), run()

    mock_ep = MagicMock()
    mock_ep.name = "bad-suite"
    # Return an instance directly (not a class) so callable() check skips instantiation,
    # but the instance fails isinstance(EvalSuiteAdapter)
    mock_ep.load.return_value = _BadAdapter()

    with patch("novafabric.evals._loader.entry_points", return_value=[mock_ep]):
        with pytest.raises(EvalSuiteError, match="does not conform"):
            load_eval_suite("bad-suite")


def test_load_eval_suite_skips_non_matching_suite_ids() -> None:
    """If the adapter's suite_id() does not match, keep searching."""
    mock_adapter_cls = _make_mock_adapter("other-suite-v1")
    mock_ep = MagicMock()
    mock_ep.load.return_value = mock_adapter_cls

    with patch("novafabric.evals._loader.entry_points", return_value=[mock_ep]):
        with pytest.raises(EvalSuiteError, match="no eval suite adapter registered"):
            load_eval_suite("requested-suite-v1")


def test_load_all_three_adapters() -> None:
    """Each of the three E-5 adapters must be discoverable via the entry-point loader.

    This test uses the real entry-point registry (populated by ``pip install -e .``),
    so it validates that the ``pyproject.toml`` entries are correct and the classes
    are importable.
    """
    from novafabric.evals.suites.agent_bench import AgentBenchAdapter
    from novafabric.evals.suites.gaia import GaiaAdapter
    from novafabric.evals.suites.swe_bench import SweBenchAdapter

    gaia = load_eval_suite("gaia-v1")
    assert isinstance(gaia, GaiaAdapter)
    assert gaia.suite_id() == "gaia-v1"

    swe = load_eval_suite("swe-bench-verified-v1")
    assert isinstance(swe, SweBenchAdapter)
    assert swe.suite_id() == "swe-bench-verified-v1"

    ab = load_eval_suite("agentbench-v1")
    assert isinstance(ab, AgentBenchAdapter)
    assert ab.suite_id() == "agentbench-v1"


# ── A broken or foreign plugin must not block the other suites ───────────────


def _broken_ep(name: str, exc: BaseException) -> Any:
    ep = MagicMock()
    ep.name = name
    ep.load.side_effect = exc
    return ep


def _ep_for(name: str, loaded: Any) -> Any:
    ep = MagicMock()
    ep.name = name
    ep.load.return_value = loaded
    return ep


def test_a_plugin_that_fails_to_import_is_skipped() -> None:
    """An ImportError in an unrelated plugin used to escape as a traceback."""
    good = _ep_for("wanted-v1", _make_mock_adapter("wanted-v1"))
    broken = _broken_ep("broken-v1", ModuleNotFoundError("No module named 'torch'"))

    with patch("novafabric.evals._loader.entry_points", return_value=[broken, good]):
        adapter = load_eval_suite("wanted-v1")

    assert adapter.suite_id() == "wanted-v1"


def test_a_foreign_non_conforming_entry_does_not_block_a_match() -> None:
    class _NotAnAdapter:
        pass

    foreign = _ep_for("foreign", _NotAnAdapter())
    good = _ep_for("wanted-v1", _make_mock_adapter("wanted-v1"))

    with patch("novafabric.evals._loader.entry_points", return_value=[foreign, good]):
        adapter = load_eval_suite("wanted-v1")

    assert adapter.suite_id() == "wanted-v1"


def test_an_adapter_whose_constructor_or_suite_id_raises_is_skipped() -> None:
    def _raising_ctor() -> Any:
        raise RuntimeError("needs a GPU")

    class _RaisingId(_make_mock_adapter("x")):  # type: ignore[misc]
        def suite_id(self) -> str:
            raise ValueError("bad config")

    eps = [
        _ep_for("ctor-raises", _raising_ctor),
        _ep_for("id-raises", _RaisingId),
        _ep_for("wanted-v1", _make_mock_adapter("wanted-v1")),
    ]
    with patch("novafabric.evals._loader.entry_points", return_value=eps):
        adapter = load_eval_suite("wanted-v1")

    assert adapter.suite_id() == "wanted-v1"


def test_no_match_names_every_skipped_entry_point() -> None:
    """The requested suite may be the broken one: the error says why it is absent."""
    eps = [
        _broken_ep("wanted-v1", ModuleNotFoundError("No module named 'torch'")),
        _ep_for("other-v1", _make_mock_adapter("other-v1")),
    ]
    with patch("novafabric.evals._loader.entry_points", return_value=eps):
        with pytest.raises(EvalSuiteError) as info:
            load_eval_suite("wanted-v1")

    message = str(info.value)
    assert "no eval suite adapter registered for suite_id='wanted-v1'" in message
    assert "'wanted-v1' could not be loaded" in message
    assert "ModuleNotFoundError: No module named 'torch'" in message
    assert "other-v1" not in message  # a loadable, non-matching adapter is not an error


def test_a_keyboard_interrupt_is_not_swallowed() -> None:
    eps = [_broken_ep("interrupted", KeyboardInterrupt())]
    with patch("novafabric.evals._loader.entry_points", return_value=eps):
        with pytest.raises(KeyboardInterrupt):
            load_eval_suite("wanted-v1")


def test_eval_run_with_a_broken_plugin_installed_still_runs_the_smoke_suite(
    tmp_path: Path,
) -> None:
    """CLI: a broken third-party plugin first in line used to crash `nova eval run`."""
    from importlib.metadata import entry_points as real_entry_points

    from typer.testing import CliRunner

    from novafabric.cli.main import app

    capsule = tmp_path / "capsule"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text('schema_version: "0.1.0"\nrun_id: r1\n')
    (capsule / "replay.yaml").write_text("mode: mocked\n")

    eps = [_broken_ep("zz-broken", ModuleNotFoundError("No module named 'torch'"))]
    eps += list(real_entry_points(group="novafabric.eval_suites"))
    with patch("novafabric.evals._loader.entry_points", return_value=eps):
        result = CliRunner().invoke(
            app, ["eval", "run", "--suite", "novafabric-smoke-v1", str(capsule)]
        )

    assert result.exit_code == 0, result.output  # ran, and the smoke suite passed


def test_eval_run_for_a_broken_plugin_suite_exits_1_without_a_traceback(
    tmp_path: Path,
) -> None:
    from typer.testing import CliRunner

    from novafabric.cli.main import app

    eps = [_broken_ep("wanted-v1", ModuleNotFoundError("No module named 'torch'"))]
    with patch("novafabric.evals._loader.entry_points", return_value=eps):
        result = CliRunner().invoke(app, ["eval", "run", "--suite", "wanted-v1", str(tmp_path)])

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)  # a clean exit, not a traceback
    assert "could not be loaded" in " ".join(result.output.split())

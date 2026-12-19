"""A NUL in ``replay_policy_ref`` fails the smoke check instead of the run.

``os.lstat`` raises ``ValueError`` ("embedded null byte") on a path with a NUL,
and ``_is_root_regular_file`` caught only ``OSError``, so a manifest naming
``"replay.yaml\\0"`` made ``SmokeAdapter.run`` raise rather than return a
failed ``replay_policy_present`` metric.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from novafabric.evals.suites.smoke import SmokeAdapter, _is_root_regular_file


def _capsule(tmp_path: Path, ref: str) -> Path:
    capsule_dir = tmp_path / "capsule"
    capsule_dir.mkdir()
    (capsule_dir / "capsule.yaml").write_text(
        yaml.dump({"run_id": "01TESTNUL", "replay_policy_ref": ref})
    )
    (capsule_dir / "replay.yaml").write_text("allow_readonly: true\n")
    return capsule_dir


@pytest.mark.parametrize("ref", ["replay.yaml\x00", "\x00", "re\x00play.yaml"])
def test_a_nul_in_the_policy_ref_fails_the_metric_not_the_run(
    tmp_path: Path, ref: str
) -> None:
    capsule_dir = _capsule(tmp_path, ref)
    # The YAML round trip keeps the NUL, so the adapter really sees it.
    assert "\x00" in yaml.safe_load((capsule_dir / "capsule.yaml").read_text())[
        "replay_policy_ref"
    ]

    result = SmokeAdapter().run(capsule_dir, {})

    metrics = {m.name: m.passed for m in result.metrics}
    assert metrics == {"capsule_schema": True, "replay_policy_present": False}
    assert result.passed is False


def test_the_same_capsule_passes_with_a_clean_ref(tmp_path: Path) -> None:
    result = SmokeAdapter().run(_capsule(tmp_path, "replay.yaml"), {})
    assert result.passed is True


def test_helper_refuses_a_nul_without_calling_lstat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _boom(*_a: object, **_k: object) -> None:
        raise AssertionError("lstat must not be reached for a NUL name")

    # ``smoke.os`` is the ``os`` module, so the patch is process-wide: undo it before
    # fixture teardown, which resolves paths.
    with monkeypatch.context() as patched:
        patched.setattr("novafabric.evals.suites.smoke.os.lstat", _boom)
        assert _is_root_regular_file(tmp_path, "replay.yaml\x00") is False


def test_helper_treats_a_valueerror_from_lstat_as_not_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _raise(*_a: object, **_k: object) -> None:
        raise ValueError("path not representable on this filesystem")

    with monkeypatch.context() as patched:
        patched.setattr("novafabric.evals.suites.smoke.os.lstat", _raise)
        assert _is_root_regular_file(tmp_path, "replay.yaml") is False

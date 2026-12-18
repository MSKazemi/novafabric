from __future__ import annotations

import os
import stat
from datetime import datetime, timezone
from pathlib import Path

import yaml

from novafabric import _bounded_yaml
from novafabric._capsule_fs import read_capsule_member_or_none
from novafabric.evals.result import EvalResult, Metric

_SUITE_ID = "novafabric-smoke-v1"
_SUITE_VERSION = "0.1.0"
#: What every capture path writes, and records as ``replay_policy_ref``.
_DEFAULT_REPLAY_POLICY = "replay.yaml"
#: The bound every other manifest reader applies (``_capsule_manifest``,
#: ``promote.capsule_digest``). A larger ``capsule.yaml`` is refused, not read
#: whole into memory, and fails ``capsule_schema``.
_MAX_CAPSULE_YAML_BYTES = 16 * 1024 * 1024


class SmokeAdapter:
    """Built-in smoke suite — runs entirely in host Python, no container.

    Checks two invariants on the capsule directory:

    1. ``capsule.yaml`` exists, is at most 16 MiB, and is valid YAML whose
       ``run_id`` is a non-empty string (``run_id: null`` or ``""`` is no run id).
    2. The replay policy the manifest names in ``replay_policy_ref`` (default
       ``replay.yaml``) is a regular file directly in the capsule root — not a
       symlink, not a path outside the root.

    The OCI digest is the empty string because no container is required.
    """

    def suite_id(self) -> str:
        return _SUITE_ID

    def version(self) -> str:
        return _SUITE_VERSION

    def oci_digest(self) -> str:
        return ""

    def run(self, capsule_path: Path, config: dict[str, str]) -> EvalResult:  # noqa: ARG002
        metrics: list[Metric] = []
        capsule_id = "unknown"

        # ── Metric 1: capsule.yaml exists and has run_id ──────────────────────
        capsule_yaml_path = capsule_path / "capsule.yaml"
        capsule_schema_passed = False
        data: object = None
        if capsule_yaml_path.exists():
            try:
                capsule_text = (
                    read_capsule_member_or_none(
                        capsule_yaml_path,
                        operation="smoke eval",
                        max_bytes=_MAX_CAPSULE_YAML_BYTES,
                    )
                    or ""
                )
                data = _bounded_yaml.safe_load(capsule_text)
                run_id = data.get("run_id") if isinstance(data, dict) else None
                # A key that is present but null, empty or not a string is not a
                # run id: it passed before and was reported as capsule_id "None".
                if isinstance(run_id, str) and run_id.strip():
                    capsule_schema_passed = True
                    capsule_id = run_id
            except (yaml.YAMLError, RecursionError):
                # RecursionError: PyYAML composes nested nodes recursively, so a
                # deeply nested document fails the check instead of the whole run.
                pass

        metrics.append(
            Metric(
                name="capsule_schema",
                value=1.0 if capsule_schema_passed else 0.0,
                unit="score",
                threshold=1.0,
                passed=capsule_schema_passed,
            )
        )

        # ── Metric 2: the manifest's replay policy file exists ────────────────
        ref = (
            data.get("replay_policy_ref", _DEFAULT_REPLAY_POLICY)
            if isinstance(data, dict)
            else _DEFAULT_REPLAY_POLICY
        )
        replay_policy_passed = _is_root_regular_file(capsule_path, ref)
        metrics.append(
            Metric(
                name="replay_policy_present",
                value=1.0 if replay_policy_passed else 0.0,
                unit="score",
                threshold=1.0,
                passed=replay_policy_passed,
            )
        )

        overall_passed = all(m.passed for m in metrics)

        return EvalResult(
            schema_version="0.1.0",
            suite_id=_SUITE_ID,
            suite_version=_SUITE_VERSION,
            oci_digest="",
            run_at=datetime.now(timezone.utc),
            capsule_id=capsule_id,
            passed=overall_passed,
            metrics=metrics,
            statistical_context=None,
            notes=None,
        )


def _is_root_regular_file(capsule_path: Path, name: object) -> bool:
    """True when *name* is a plain file name of a regular file in the capsule root.

    A separator would reach a subdirectory or, absolute, replace the root; ``""``,
    ``.`` and ``..`` name directories, which ``S_ISREG`` already rejects. A NUL
    names no file (``lstat`` raises ``ValueError`` on one), so it fails the
    check instead of the whole run.
    """
    if not isinstance(name, str) or "/" in name or "\\" in name or "\x00" in name:
        return False
    try:
        return stat.S_ISREG(os.lstat(capsule_path / name).st_mode)
    except (OSError, ValueError):
        return False

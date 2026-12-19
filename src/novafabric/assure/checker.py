from __future__ import annotations

from pathlib import Path

from novafabric.assure.checks import ALL_CHECKS, BaseCheck, read_yaml_mapping
from novafabric.assure.integrity import check_integrity, uncovered_evidence
from novafabric.assure.models import AssuranceReport


class AssuranceChecker:
    def __init__(self, checks: list[BaseCheck] | None = None) -> None:
        self._checks = checks if checks is not None else ALL_CHECKS

    def check_all(self, capsule_dir: Path) -> AssuranceReport:
        # Present but unusable (a link, FIFO, directory, not YAML):
        # CapsuleRequiredFileError.
        manifest = read_yaml_mapping(capsule_dir / "capsule.yaml")
        run_id = manifest.get("run_id")
        if not isinstance(run_id, str) or not run_id:
            run_id = "unknown"

        uncovered = uncovered_evidence(capsule_dir)
        results = [
            check.without_uncovered(check.run(capsule_dir), uncovered, capsule_dir)
            for check in self._checks
        ]
        integrity, integrity_detail = check_integrity(capsule_dir)
        return AssuranceReport(
            run_id=run_id,
            capsule_path=str(capsule_dir),
            results=results,
            integrity=integrity,
            integrity_detail=integrity_detail,
        )

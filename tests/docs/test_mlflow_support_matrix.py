"""The MLflow guide claims a version only where the live check pins and calls it.

This cannot show that the live check was run: that is a person's word, with a date, in
``integrations/mlflow/README.md``. It catches a claim nothing in the repository could have
produced: another version, or a function the check never calls.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
GUIDE = REPO / "docs" / "integrations" / "mlflow.md"
LIVE = REPO / "integrations" / "mlflow" / "live"
#: Named in the guide as read in MLflow's source, and as not working. Never as tested.
READ_ONLY_VERSIONS = {"3.6.0"}
_VERSION = re.compile(r"\b\d+\.\d+\.\d+\b")


def pinned() -> str:
    text = (LIVE / "check.py").read_text(encoding="utf-8")
    (version,) = re.findall(r'^MLFLOW_VERSION = "([\d.]+)"$', text, re.M)
    return str(version)


def matrix(text: str) -> list[list[str]]:
    """The support matrix's rows: capability, status, since, tested against."""
    table = text.partition("## Support matrix")[2].partition("\n## ")[0]
    rows = [
        [cell.strip() for cell in line.strip("|").split("|")]
        for line in table.splitlines()
        if line.startswith("|")
    ]
    return rows[2:]


def problems(text: str, version: str, called: str) -> list[str]:
    """What the matrix claims and the live check cannot have shown."""
    found = []
    for row in matrix(text):
        capability, status, _, tested = row
        versions = _VERSION.findall(tested)
        found += [f"{capability}: {v} is not the version checked" for v in versions if v != version]
        if status == "not available" and versions:
            found.append(f"{capability}: not available, but tested")
        if not versions:
            continue
        functions = re.findall(r"`([a-z]+(?:_[a-z]+)+)`", capability)
        found += [f"{name} is never called" for name in functions if name not in called]
    return found


def _called() -> str:
    return (LIVE / "nova_side.py").read_text(encoding="utf-8")


def test_the_matrix_claims_only_the_version_and_calls_of_the_live_check() -> None:
    text = GUIDE.read_text(encoding="utf-8")
    tested = [row for row in matrix(text) if _VERSION.search(row[3])]
    assert len(tested) >= 10, "the matrix was not read"
    # Sent by the two rows below it in the matrix, as that row says.
    called = _called() + " export_capsule"

    assert problems(text, pinned(), called) == []


@pytest.mark.parametrize(
    ("row", "problem"),
    [
        ("| Look up (`lookup_run`) | experimental | 0.1.0 | 3.19.0, 3.20.0 |", "3.20.0 is not"),
        ("| New (`never_called`) | experimental | 0.1.0 | 3.19.0 |", "never_called is never"),
        ("| A command | not available | — | 3.19.0 |", "not available, but tested"),
    ],
)
def test_a_stale_or_invented_claim_is_caught(row: str, problem: str) -> None:
    text = f"## Support matrix\n\n| C | S | S | T |\n|---|---|---|---|\n{row}\n\n## Next\n"

    (said,) = problems(text, "3.19.0", "lookup_run")
    assert problem in said


def test_every_mlflow_version_in_the_public_pages_is_the_checked_one() -> None:
    pages = [
        GUIDE,
        REPO / "docs" / "integrations" / "mlflow-registry.md",
        REPO / "docs" / "integrations" / "README.md",
        REPO / "docs" / "cli-reference.md",
        REPO / "integrations" / "mlflow" / "README.md",
        REPO / "tests" / "fixtures" / "otlp" / "mlflow" / "README.md",
    ]
    for page in pages:
        named = set(re.findall(r"MLflow (\d+\.\d+(?:\.\d+)?)", page.read_text(encoding="utf-8")))
        assert named <= {pinned()} | READ_ONLY_VERSIONS, page
    assert "No other MLflow version has" in GUIDE.read_text(encoding="utf-8")


def test_the_recorded_exports_come_from_the_checked_version() -> None:
    recorder = REPO / "tests" / "fixtures" / "otlp" / "mlflow" / "generate.py"
    assert f'PINNED = "{pinned()}"' in recorder.read_text(encoding="utf-8")

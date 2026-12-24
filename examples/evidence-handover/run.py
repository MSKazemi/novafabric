"""SYNTHETIC evidence hand-over: three runs in scope, two handed to a reviewer.

    python examples/evidence-handover/run.py OUTPUT_DIR

The runs, the exporter and the authority are invented. No network, no model, no account.
The reviewer's half uses only the ZIP and the exporter's public key.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
LABEL = "SYNTHETIC"
EXPORTED_BY = "SYNTHETIC exporter"
AUTHORITY = "SYNTHETIC review request 1"
NOT_COVERED = (
    "that the list of three runs is every run that happened",
    "that the export was authorized: the exporter's words are recorded, not checked",
    "that a capture is complete",
    "who signed: this script makes the key, so a reviewer needs one from the signer directly",
)


def _nova(home: Path, *args: object) -> subprocess.CompletedProcess[str]:
    """The real CLI, with nothing of the caller's NovaFabric state or provider keys."""
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.upper().startswith(("NOVA", "OPENAI_", "ANTHROPIC_"))
        and not name.upper().endswith("_PROXY")
    }
    return subprocess.run(
        [sys.executable, "-m", "novafabric.cli.main", *map(str, args)],
        env={**env, "NOVAFABRIC_HOME": str(home)},
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )


def _must(done: subprocess.CompletedProcess[str]) -> None:
    if done.returncode:
        raise RuntimeError(f"nova exited {done.returncode}: {(done.stdout + done.stderr)[-2000:]}")


def _hide_the_missing_run(source: Path, target: Path) -> None:
    """A copy whose ``selection.json`` claims that nothing was left out."""
    with zipfile.ZipFile(source) as src, zipfile.ZipFile(target, "w") as dst:
        for name in src.namelist():
            data = src.read(name)
            if name == "selection.json":
                declared = json.loads(data)
                declared["left_out_run_ids"] = []
                declared["counts"].update(left_out=0, listed=declared["counts"]["held"])
                data = json.dumps(declared).encode()
            dst.writestr(name, data)


def _review(home: Path, bundle: Path, public_key: Path) -> dict[str, Any]:
    done = _nova(home, "verify", bundle, "--public-key", public_key, "--json")
    said = json.loads(done.stdout)
    return {
        "exit_code": done.returncode,
        "valid": said["valid"],
        "selection": said.get("selection"),
    }


def run(out: Path) -> dict[str, Any]:
    """Run the whole flow once in the new directory *out* and return the report."""
    from novafabric.evidence.signing import generate_keypair

    out = out.resolve()
    exporter, reviewer = out / "exporter", out / "reviewer"
    exporter.mkdir(parents=True)
    reviewer.mkdir()

    # The exporter: three runs in scope, two of them handed over.
    home = exporter / "home"
    key, public_key = generate_keypair(exporter / "keys")
    capsules: list[Path] = []
    for ticket in ("1", "2", "3"):
        runs = exporter / f"ticket-{ticket}"
        _must(
            _nova(
                home, "capture", "--output-dir", runs, "--",
                sys.executable, HERE / "agent.py", ticket,
            )  # fmt: skip
        )
        capsules += [p for p in runs.iterdir() if (p / "capsule.yaml").is_file()]
    scope = exporter / "runs-in-scope.txt"
    scope.write_text("".join(f"{c.name}\n" for c in capsules), encoding="utf-8")
    bundle = exporter / "handover.zip"
    _must(
        _nova(
            home, "evidence", "export-selection", *capsules[:2],
            "--population", scope, "--key", key, "--output", bundle,
            "--exported-by", EXPORTED_BY, "--authority", AUTHORITY,
        )  # fmt: skip
    )
    key.unlink()  # A throwaway key: nothing below needs it.

    # The reviewer: another folder and an empty home, with the ZIP and the public key.
    received = Path(shutil.copy(bundle, reviewer))
    pinned = Path(shutil.copy(public_key, reviewer / "exporter.pub.pem"))
    altered = reviewer / "altered.zip"
    _hide_the_missing_run(received, altered)
    other_key, other_public = generate_keypair(reviewer / "another-signer")
    other_key.unlink()
    review_home = reviewer / "home"
    report = {
        "label": LABEL,
        "runs_in_scope": [c.name for c in capsules],
        "reviews": {
            "received": _review(review_home, received, pinned),
            "altered": _review(review_home, altered, pinned),
            "another_key": _review(review_home, received, other_public),
        },
        "not_covered": list(NOT_COVERED),
    }
    (out / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def passed(report: dict[str, Any]) -> bool:
    """The reviewer sees a sound, partial hand-over, and neither wrong input verifies."""
    reviews, scope = report["reviews"], report["runs_in_scope"]
    said = reviews["received"]["selection"] or {}
    return (
        reviews["received"]["exit_code"] == 0
        and said.get("partial") is True
        and (said["listed"], said["held"], said["left_out"]) == (3, 2, 1)
        and said["left_out_run_ids"] == scope[2:]
        and said["export_statement"]["authority"] == AUTHORITY
        and not any(reviews[name]["valid"] for name in ("altered", "another_key"))
        and all(reviews[name]["exit_code"] == 1 for name in ("altered", "another_key"))
    )


def main(argv: list[str]) -> int:
    if len(argv) != 1 or Path(argv[0]).exists():
        sys.stderr.write("usage: run.py OUTPUT_DIR (a directory that does not exist)\n")
        return 2
    report = run(Path(argv[0]))
    sys.stdout.write(json.dumps(report, indent=2) + "\n")
    return 0 if passed(report) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

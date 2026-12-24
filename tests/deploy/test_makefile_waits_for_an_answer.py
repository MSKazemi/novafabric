"""``make dev-up`` says the stack is ready only when it answers, and shows its own token.

It waited for the token file. That file is on the data volume and outlives the container, so
it was found at once while a container kept failing at start. ``docker compose`` is replaced
by a stub that answers for the container; the targets run for real.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(shutil.which("make") is None, reason="needs make")


def _make(tmp_path: Path, target: str, *, answers: bool, mode: str = "") -> tuple[int, str]:
    """Run *target* against a container that has both token files."""
    home = tmp_path / "home"
    home.mkdir()
    (home / ".serve-token").write_text("dashboard-token\n")
    (home / ".server-token").write_text("server-token\n")
    stub = tmp_path / "compose"
    stub.write_text(
        "#!/bin/sh\n"
        'echo "$@" >> "$0.log"\n'
        "shift 3\n"  # exec -T nova
        f'[ "$1" != python ] || exit {0 if answers else 1}\n'
        f'NOVAFABRIC_HOME="{home}" NOVA_MODE="{mode}" exec "$@"\n'
    )
    stub.chmod(0o755)
    result = subprocess.run(
        ["make", "--no-print-directory", target, f"COMPOSE={stub}", "WAIT_SECONDS=1"],
        cwd=REPO, capture_output=True, text=True, timeout=60,
    )
    assert "/livez" in Path(f"{stub}.log").read_text() or target != "_wait-token"
    return result.returncode, result.stdout


def test_a_container_that_does_not_answer_is_not_ready(tmp_path: Path) -> None:
    code, said = _make(tmp_path, "_wait-token", answers=False)
    assert code != 0
    assert "does not answer after 1s" in said


def test_a_container_that_answers_is_ready(tmp_path: Path) -> None:
    code, said = _make(tmp_path, "_wait-token", answers=True)
    assert code == 0, said


@pytest.mark.parametrize(
    ("mode", "shown", "hidden"),
    [("", "dashboard-token", "server-token"), ("server", "server-token", "dashboard-token")],
)
def test_the_token_of_the_running_mode_is_shown(
    tmp_path: Path, mode: str, shown: str, hidden: str
) -> None:
    code, said = _make(tmp_path, "docker-token", answers=True, mode=mode)
    assert code == 0, said
    assert shown in said and hidden not in said
    assert ("/dashboard" in said) == (mode != "server")

"""The unit job pre-pulls the images the live-Docker tests run, once, with a bounded retry.

``tests/docker-images.txt`` is what ``scripts/ci_prepull_test_images.sh`` pulls before pytest
(``.github/workflows/ci.yml``, job ``unit``). These tests keep that list equal to the images
the tests really run, check the workflow step, and run the script against a fake ``docker``.
"""

from __future__ import annotations

import ast
import os
import re
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
TESTS = REPO / "tests"
MANIFEST = TESTS / "docker-images.txt"
SCRIPT = REPO / "scripts" / "ci_prepull_test_images.sh"
CI = REPO / ".github" / "workflows" / "ci.yml"

#: Run on purpose by the lazy pull alone: each is heavy, and one shard runs it.
LAZY_ONLY = {"apache/age:release_PG16_1.6.0", "janusgraph/janusgraph:1.1.0"}
#: Tests of the helpers themselves: their image names are fakes, nothing is pulled.
FAKE_IMAGES = {
    "test_docker_image_helper.py",
    "test_container_start_policy.py",
    "deploy/test_nats_container_start.py",
    "deploy/test_oci_registry_helper.py",
}
_PINNED = r"[a-z0-9][a-z0-9./_-]*(:[A-Za-z0-9._-]+(@sha256:[0-9a-f]{64})?|@sha256:[0-9a-f]{64})"
_HELPERS = ("skip_if_image_rate_limited", "run_docker", "started_container", "testcontainers")


def manifest_images(text: str) -> list[str]:
    lines = (line.split("#", 1)[0].strip() for line in text.splitlines())
    return [line for line in lines if line]


def _consts(tree: ast.Module) -> dict[str, str]:
    """Module-level ``NAME = "str"`` and f-strings built from earlier ones."""
    found: dict[str, str] = {}
    for node in tree.body:
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1):
            continue
        target, value = node.targets[0], node.value
        if not isinstance(target, ast.Name):
            continue
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            found[target.id] = value.value
        elif isinstance(value, ast.JoinedStr):
            parts = [
                v.value
                if isinstance(v, ast.Constant)
                else found.get(getattr(getattr(v, "value", None), "id", ""))
                for v in value.values
            ]
            if all(isinstance(p, str) for p in parts):
                found[target.id] = "".join(parts)  # type: ignore[arg-type]
    return found


def images_in(source: str) -> set[str]:
    """Images a test file hands to the pulling helpers, or names in an ``*IMAGE`` constant.

    A file that does not use the helpers runs no container, so its constants are not images.
    """
    if not any(h in source for h in _HELPERS):
        return set()
    tree = ast.parse(source)
    consts = _consts(tree)

    def text(expr: ast.expr) -> str | None:
        if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
            return expr.value
        return consts.get(expr.id) if isinstance(expr, ast.Name) else None

    found = {value for name, value in consts.items() if re.search(r"(^|_)IMAGE$", name)}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
        args: list[ast.expr] = []
        if name == "skip_if_image_rate_limited" or name.endswith("Container"):
            args += node.args[:1]
        args += [k.value for k in node.keywords if k.arg == "image"]
        found |= {t for a in args if (t := text(a))}
    return found


def images_the_tests_run() -> set[str]:
    found: set[str] = set()
    for path in sorted(TESTS.rglob("*.py")):
        rel = path.relative_to(TESTS)
        if rel.parts[0] in ("docs", "fixtures") or rel.as_posix() in FAKE_IMAGES:
            continue
        if path.name == "_docker_image.py":
            continue
        found |= images_in(path.read_text(encoding="utf-8"))
    return found


def _compose_images(path: Path) -> set[str]:
    services = yaml.safe_load(path.read_text(encoding="utf-8"))["services"]
    return {str(s["image"]) for name, s in services.items() if name.startswith("nats")}


def test_the_list_holds_the_images_the_tests_run() -> None:
    running = images_the_tests_run() - LAZY_ONLY
    # Images the tests take from a compose file, not from a literal.
    running |= _compose_images(REPO / "deploy" / "docker" / "docker-compose.yml")
    running |= _compose_images(REPO / "deploy" / "hpc" / "test-cluster" / "docker-compose.yml")
    config = pytest.importorskip("testcontainers.core.config")
    running.add(config.testcontainers_config.ryuk_image)  # the reaper starts with the first one
    listed = set(manifest_images(MANIFEST.read_text(encoding="utf-8")))
    assert listed == running, (
        f"in the tests but not in tests/docker-images.txt: {sorted(running - listed)}; "
        f"in the list but not run by any test: {sorted(listed - running)}"
    )


def test_the_images_left_to_the_lazy_pull_are_still_run_and_not_listed() -> None:
    listed = set(manifest_images(MANIFEST.read_text(encoding="utf-8")))
    assert not LAZY_ONLY & listed
    assert LAZY_ONLY <= images_the_tests_run(), "a LAZY_ONLY image is no longer run by a test"


def test_every_listed_image_is_pinned_and_listed_once() -> None:
    listed = manifest_images(MANIFEST.read_text(encoding="utf-8"))
    assert len(listed) == len(set(listed)), "an image is listed twice"
    for image in listed:
        assert re.fullmatch(_PINNED, image), f"{image} has no tag or digest, so it would drift"


def test_the_scan_sees_a_new_image_and_ignores_a_fake_one() -> None:
    src = (
        "from _docker_image import skip_if_image_rate_limited\n"
        "NEW_IMAGE = 'acme/new:1'\n"
        "def t():\n"
        "    skip_if_image_rate_limited('acme/lit:2')\n"
        "    run_docker('run', 'acme/kw:3', image='acme/kw:3', timeout=1)\n"
    )
    assert images_in(src) == {"acme/new:1", "acme/lit:2", "acme/kw:3"}
    assert images_in("IMAGE = 'not/a-test-image:1'\n") == set()
    assert not re.fullmatch(_PINNED, "nats"), "an untagged image must fail the pin check"


def test_the_unit_job_prepulls_once_before_pytest() -> None:
    steps = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]["unit"]["steps"]
    runs = [str(s.get("run", "")) for s in steps]
    pulls = [i for i, r in enumerate(runs) if "ci_prepull_test_images.sh" in r]
    pytests = [i for i, r in enumerate(runs) if "pytest" in r]
    assert len(pulls) == 1, "the unit job must pre-pull exactly once"
    assert pytests and pulls[0] < min(pytests), "the pre-pull must come before pytest"
    assert not steps[pulls[0]].get("continue-on-error"), "the script itself never fails the job"
    assert SCRIPT.is_file() and os.access(SCRIPT, os.X_OK)
    assert SCRIPT.stat().st_mode & stat.S_IXUSR


# --- the script, against a fake docker --------------------------------------------------------


def _fake_docker(bin_dir: Path, *, pull: str, present: tuple[str, ...] = (), info: int = 0) -> Path:
    """A ``docker`` that logs every call; ``pull`` is shell run for ``docker pull``."""
    log = bin_dir / "calls.log"
    docker = bin_dir / "docker"
    docker.write_text(
        "#!/bin/bash\n"
        f'echo "$*" >> "{log}"\n'
        'case "$1 $2" in\n'
        f'  "info "*) exit {info} ;;\n'
        '  "image inspect")\n'
        f'    case " {" ".join(present)} " in *" $3 "*) exit 0 ;; esac; exit 1 ;;\n'
        f"  *) ;;\nesac\n"
        'if [ "$1" = pull ]; then\n'
        f"  {pull}\n"
        "fi\n",
        encoding="utf-8",
    )
    docker.chmod(0o755)
    return log


def _run_script(
    tmp_path: Path, images: list[str], **fake: object
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = _fake_docker(bin_dir, **fake)  # type: ignore[arg-type]
    manifest = tmp_path / "images.txt"
    manifest.write_text("# a comment\n\n" + "\n".join(f"{i}  # trailing" for i in images) + "\n")
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "NOVA_PREPULL_PAUSE": "0",
        "NOVA_PREPULL_TIMEOUT": "1",
    }
    res = subprocess.run(
        ["bash", str(SCRIPT), str(manifest)],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return res, calls


def _pulls(calls: list[str], image: str) -> int:
    return calls.count(f"pull --quiet {image}")


def test_the_script_pulls_each_listed_image_once_when_pulls_succeed(tmp_path: Path) -> None:
    res, calls = _run_script(tmp_path, ["a:1", "b:2", "c:3"], pull="exit 0")
    assert res.returncode == 0, res.stderr
    assert [_pulls(calls, i) for i in ("a:1", "b:2", "c:3")] == [1, 1, 1]
    assert "3 image(s)" in res.stdout


def test_the_script_does_not_pull_an_image_that_is_already_there(tmp_path: Path) -> None:
    res, calls = _run_script(tmp_path, ["a:1", "b:2"], pull="exit 0", present=("a:1",))
    assert res.returncode == 0
    assert (_pulls(calls, "a:1"), _pulls(calls, "b:2")) == (0, 1)


def test_the_script_retries_a_failing_pull_a_bounded_number_of_times_and_shows_stderr(
    tmp_path: Path,
) -> None:
    res, calls = _run_script(
        tmp_path,
        ["bad:1", "good:1"],
        pull='[ "$3" = good:1 ] && exit 0; echo "daemon said no" >&2; exit 1',
    )
    assert res.returncode == 0, "a failed pre-pull must not fail the job"
    assert _pulls(calls, "bad:1") == 3, "three tries by default, no more"
    assert _pulls(calls, "good:1") == 1
    assert "::warning::docker pull bad:1 failed after 3 attempts" in res.stdout
    assert "daemon said no" in res.stdout, "docker's own stderr is the evidence"


def test_the_script_succeeds_on_a_retry_after_a_transient_failure(tmp_path: Path) -> None:
    flag = tmp_path / "failed-once"
    pull = f'if [ -e "{flag}" ]; then exit 0; fi; touch "{flag}"; echo "EOF" >&2; exit 1'
    res, calls = _run_script(tmp_path, ["flaky:1"], pull=pull)
    assert res.returncode == 0
    assert _pulls(calls, "flaky:1") == 2
    assert "::warning::" not in res.stdout and "pulled    flaky:1 (attempt 2)" in res.stdout


def test_the_script_does_not_retry_a_registry_rate_limit(tmp_path: Path) -> None:
    pull = (
        'echo "toomanyrequests: You have reached your unauthenticated pull rate limit" >&2; exit 1'
    )
    res, calls = _run_script(tmp_path, ["limited:1"], pull=pull)
    assert res.returncode == 0
    assert _pulls(calls, "limited:1") == 1, "every try counts against the limit"
    assert "rate limit" in res.stdout


def test_the_script_bounds_a_hung_pull(tmp_path: Path) -> None:
    res, calls = _run_script(
        tmp_path, ["hung:1"], pull="exec sleep 30"
    )  # NOVA_PREPULL_TIMEOUT is 1 s above
    assert res.returncode == 0
    assert _pulls(calls, "hung:1") == 3
    assert "timed out after 1s" in res.stdout


def test_the_script_warns_and_pulls_nothing_when_no_daemon_answers(tmp_path: Path) -> None:
    res, calls = _run_script(tmp_path, ["a:1"], pull="exit 0", info=1)
    assert res.returncode == 0
    assert _pulls(calls, "a:1") == 0
    assert "no Docker daemon" in res.stdout


def test_the_script_refuses_a_bad_bound(tmp_path: Path) -> None:
    res = subprocess.run(
        ["bash", str(SCRIPT), str(MANIFEST)],
        env={**os.environ, "NOVA_PREPULL_ATTEMPTS": "0"},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert res.returncode == 2

"""A real container that cannot start fails the test and is removed."""

from __future__ import annotations

import shutil
import subprocess
import uuid

import _docker_image
import pytest

pytestmark = pytest.mark.container

_IMAGE = "postgres:16-alpine"


def _cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize("stage", ["start", "ready"])
def test_a_broken_container_is_a_failure_and_is_removed(stage: str) -> None:
    # The CLI is the oracle on purpose: the helper's own daemon check is under test.
    if shutil.which("docker") is None or _cli("info").returncode != 0:
        pytest.skip("docker daemon not reachable")
    try:
        from testcontainers.core.container import DockerContainer
        from testcontainers.core.wait_strategies import LogMessageWaitStrategy
    except ImportError:
        pytest.skip("testcontainers not installed")
    label = f"nf-start-policy-{uuid.uuid4().hex[:8]}"

    def create() -> DockerContainer:
        kwargs: dict[str, object] = {"labels": {label: "1"}}
        if stage == "start":
            kwargs["entrypoint"] = "/does/not/exist"
        box = DockerContainer(_IMAGE).with_kwargs(**kwargs).with_command(["sh", "-c", "exit 3"])
        if stage == "ready":
            box.waiting_for(LogMessageWaitStrategy("never").with_startup_timeout(10))
        return box

    # BaseException, then the exact type: a helper that skips must turn this red.
    with pytest.raises(BaseException) as caught:  # noqa: B017, PT011
        with _docker_image.started_container("broken container", create):
            raise AssertionError("the body must not run")
    assert caught.type is pytest.fail.Exception, repr(caught.value)
    assert "broken container did not start" in str(caught.value)
    assert _cli("ps", "-aq", "--filter", f"label={label}").stdout.strip() == ""

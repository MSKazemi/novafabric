"""An evidence subject outside ``nova.`` stops the hub, and the guide says what the
server's message means.

The message comes from nats-server, not from this repository, so the test starts
the real server on the shipped config and reads what it prints: if a release words
it differently, the guide's quotation no longer matches and this fails.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from .test_hpc_hub_auth import (
    HUB_TEMPLATE,
    README,
    Docker,
    NKey,
    _assert_refuses_to_start,
    _hub_dir,
    _hub_env,
    nats_docker,
)

__all__ = ["nats_docker"]

MESSAGE = "service import not authorized"


@pytest.mark.parametrize("subject", [">", "evidence.>"])
def test_the_servers_message_is_the_one_the_guide_explains(
    nats_docker: Docker, tmp_path: Path, subject: str
) -> None:
    env = _hub_env(NKey.new()) | {"NOVA_HUB_EVIDENCE_SUBJECT": subject}
    logs = _assert_refuses_to_start(nats_docker, _hub_dir(tmp_path, exposed=False), env)
    assert f'Error adding service import "{subject}": {MESSAGE}' in logs


def test_the_guide_and_the_template_say_to_use_a_subject_under_nova() -> None:
    guide = " ".join(README.read_text().split())
    assert f'Error adding service import "<subject>": {MESSAGE}' in guide
    assert "Set it to a subject under `nova.`" in guide
    template = " ".join(re.sub(r"(?m)^\s*#", "", HUB_TEMPLATE.read_text()).split())
    assert MESSAGE in template
    assert "Set it to a subject under `nova.`" in template

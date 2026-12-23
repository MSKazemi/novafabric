"""The runtime image gives ``nova`` a home it can write, and a NovaFabric home on a volume.

The image created ``nova`` with ``--no-create-home`` and set no ``NOVAFABRIC_HOME``, so a
plain ``docker run`` (no Compose file, no chart) resolved its default paths under a
``/home/nova`` that did not exist and that uid 1000 could not create.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DOCKERFILE = REPO / "deploy" / "docker" / "Dockerfile"


def _problems(text: str) -> list[str]:
    """What would leave ``nova`` without writable default paths in this Dockerfile."""
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    code = code.replace("\\\n", " ")
    runtime = code[code.rindex("\nFROM ") :]
    problems = []
    useradd = re.search(r"useradd [^&\n]*\bnova\b", runtime)
    if useradd is None or "--create-home --home-dir /home/nova " not in useradd.group(0):
        problems.append("useradd does not create /home/nova")
    # Made in the image: a parent that Docker creates for a mounted server.yaml is root's.
    made = re.search(r"mkdir -p [^&\n]*/home/nova/\.config/novafabric\b", runtime)
    chown = re.search(r"chown -R nova:nova [^&\n]*/home/nova(?![/\w])", runtime)
    if made is None or chown is None or chown.start() < made.start():
        problems.append("/home/nova/.config/novafabric is not created and given to nova")
    env = re.search(r"^ENV NOVAFABRIC_HOME=(\S+)$", runtime, re.M)
    volumes = re.search(r"^VOLUME (.+)$", runtime, re.M)
    if env is None or volumes is None or f'"{env.group(1)}"' not in volumes.group(1):
        problems.append("NOVAFABRIC_HOME is not set to a volume")
    return problems


def test_runtime_image_has_writable_default_homes() -> None:
    assert _problems(DOCKERFILE.read_text(encoding="utf-8")) == []


def test_an_image_without_a_home_is_reported() -> None:
    homeless = (
        "\nFROM python AS runtime\n"
        "RUN useradd --uid 1000 --no-create-home nova \\\n"
        "    && mkdir -p /data/nova && chown -R nova:nova /data\n"
        'VOLUME ["/data/nova"]\n'
    )
    assert len(_problems(homeless)) == 3


def _arbitrary_uid_problems(text: str) -> list[str]:
    """What would stop an assigned UID (group 0, as on OpenShift) from reaching the home.

    ``useradd`` makes the home 0700, and then even ``stat`` of the default ``server.yaml``
    raises ``PermissionError``, so the server does not start, mounted file or not.
    """
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    code = code.replace("\\\n", " ")
    runtime = code[code.rindex("\nFROM ") :]
    owned = re.search(r"chown -R nova:nova [^&\n]*/home/nova(?![/\w])", runtime)
    after = runtime[owned.end() :] if owned else ""
    problems = []
    if not re.search(r"chgrp 0 /home/nova(?![/\w])", after):
        problems.append("/home/nova is not given to group 0")
    if not re.search(r"chmod 0750 /home/nova(?![/\w])", after):
        problems.append("group 0 cannot traverse /home/nova")
    return problems


def test_an_assigned_uid_can_reach_the_home() -> None:
    assert _arbitrary_uid_problems(DOCKERFILE.read_text(encoding="utf-8")) == []


def test_a_private_home_is_reported() -> None:
    private = (
        "\nFROM python AS runtime\n"
        "RUN chgrp 0 /home/nova && chmod 0750 /home/nova \\\n"
        "    && chown -R nova:nova /data /home/nova\n"
    )
    assert len(_arbitrary_uid_problems(private)) == 2

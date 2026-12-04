"""The container image installs the dependency versions uv.lock pins.

Installing the wheel alone lets the resolver pick the newest PyPI release of every
dependency at build time, so the image ran versions CI never tested. On 2026-12-04
opentelemetry-api 1.46.0 made ``_logs.get_logger`` keyword-only, every FastAPI request
in an image built that afternoon raised ``TypeError``, and the Helm smoke failed.

The builder exports the lock for the image's extras (``uv export --locked``); the
runtime stage installs the wheel with ``--constraint`` on that export; both stages
name the same extras through one ``NOVA_IMAGE_EXTRAS`` value.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DOCKERFILE = REPO / "deploy" / "docker" / "Dockerfile"
_ARG = re.compile(r'^ARG NOVA_IMAGE_EXTRAS="([^"]+)"$', re.M)


def _text() -> str:
    return DOCKERFILE.read_text(encoding="utf-8")


def test_the_builder_exports_the_lock_and_fails_when_it_is_stale() -> None:
    text = _text()
    assert "uv export --locked" in text
    assert "-o dist/constraints.txt" in text
    assert "--no-emit-project" in text


def test_the_runtime_installs_the_wheel_under_the_lock_constraints() -> None:
    install = re.search(r"uv pip install --system([^\n]*\\\n)*[^\n]*", _text())
    assert install is not None, "no uv pip install --system step"
    assert "--constraint dist/constraints.txt" in install.group(0)
    assert "${NOVA_IMAGE_EXTRAS}" in install.group(0)


def test_both_stages_name_the_same_extras() -> None:
    values = _ARG.findall(_text())
    assert len(values) == 2, values
    assert len(set(values)) == 1, values
    for extra in values[0].split(","):
        assert extra, values


def test_the_image_extras_exist_in_pyproject() -> None:
    import tomllib

    extras = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "optional-dependencies"
    ]
    (value,) = set(_ARG.findall(_text()))
    missing = [e for e in value.split(",") if e not in extras]
    assert not missing, missing

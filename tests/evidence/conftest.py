"""Markers of the evidence tests.

No fixtures here: pytest binds them to the first node it builds for this directory, and
naming a file of ``tests/`` between two evidence files builds a second one. The evidence
seal stub is therefore in ``tests/conftest.py``.
"""

from __future__ import annotations

import pytest


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "released_compat: install released versions from PyPI and verify their bundles",
    )
    config.addinivalue_line(
        "markers",
        "real_seal: read the real seal of a measured pair instead of treating it as verified",
    )

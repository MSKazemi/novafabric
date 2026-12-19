"""Evidence tests treat both capsules of a measured pair as sealed and verifying.

Sealing a fixture capsule is the same for every test that needs a pair, so it is stubbed
here; a test that is about the seal opts out with ``@pytest.mark.real_seal`` and seals its
capsules with ``_seal_capsule.seal_in_place``.
"""

from __future__ import annotations

import pytest

from novafabric.replay._capsule_seal import CapsuleSeal


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "released_compat: install released versions from PyPI and verify their bundles",
    )
    config.addinivalue_line(
        "markers",
        "real_seal: read the real seal of a measured pair instead of treating it as verified",
    )


@pytest.fixture(autouse=True)
def _capsule_seals_verify(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if request.node.get_closest_marker("real_seal"):
        return
    monkeypatch.setattr(
        "novafabric.evidence.measured_outcome.read_capsule_seal",
        lambda _capsule_dir: CapsuleSeal("verified"),
    )

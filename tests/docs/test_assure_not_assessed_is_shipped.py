"""The dashboard that ``nova serve`` serves qualifies an assurance PASS.

The bundle is built by hand (``npm run build:dashboard``), so a correct source
change can ship the old, unqualified verdict. This reads the chunks the page loads.
"""

from __future__ import annotations

import pytest

from .test_replay_network_limit_is_stated import _loaded_chunks

_REBUILD = "rebuild the bundle (npm run build:dashboard)"


@pytest.fixture(scope="module")
def chunks() -> dict[str, str]:
    return _loaded_chunks()


@pytest.mark.parametrize("surface", ["ComplianceTab.", "RiskTab."])
def test_each_assurance_view_shows_the_gaps_and_the_integrity_line(
    chunks: dict[str, str], surface: str
) -> None:
    (body,) = [text for name, text in chunks.items() if name.startswith(surface)]
    for marker in ("assure-verdict", "assure-not-assessed", "assure-integrity"):
        assert marker in body, f"{surface} {marker}: {_REBUILD}"


@pytest.mark.parametrize(
    "phrase",
    [
        "Nothing assessed",
        "PASS · ",
        "} assessed",
        "no trust anchor vouches for who signed",
        "differs from what was sealed",
    ],
)
def test_the_shipped_wording_is_current(chunks: dict[str, str], phrase: str) -> None:
    assert phrase in "".join(chunks.values()), f"{phrase!r}: {_REBUILD}"

"""``publiccode.yml`` is complete and agrees with the other metadata files.

An offline check of the keys the version 0 specification requires
(https://publiccodeyml.github.io/v0/) and of the facts the file repeats. It is
not a replacement for the official parser, which fetches URLs.
"""

from __future__ import annotations

import copy
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def publiccode() -> dict[str, Any]:
    data = yaml.safe_load((REPO / "publiccode.yml").read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _missing_keys(data: dict[str, Any]) -> list[str]:
    """Mandatory keys that are absent or empty, as dotted paths."""
    required = [
        "publiccodeYmlVersion",
        "name",
        "url",
        "platforms",
        "developmentStatus",
        "softwareType",
        "description.en.shortDescription",
        "description.en.longDescription",
        "description.en.features",
        "legal.license",
        "maintenance.type",
        "maintenance.contacts",
        "localisation.availableLanguages",
    ]
    missing = []
    for path in required:
        node: Any = data
        for part in path.split("."):
            node = node.get(part) if isinstance(node, dict) else None
        if not node:
            missing.append(path)
    # A boolean: false is a valid answer, so test presence rather than truth.
    if "localisationReady" not in data.get("localisation", {}):
        missing.append("localisation.localisationReady")
    return missing


def test_required_keys_are_present(publiccode: dict[str, Any]) -> None:
    assert _missing_keys(publiccode) == []
    assert publiccode["publiccodeYmlVersion"] == "0"


def test_a_missing_mandatory_key_is_reported(publiccode: dict[str, Any]) -> None:
    broken = copy.deepcopy(publiccode)
    del broken["description"]["en"]["features"]
    del broken["localisation"]["localisationReady"]
    assert _missing_keys(broken) == [
        "description.en.features",
        "localisation.localisationReady",
    ]


def test_description_lengths_are_within_the_specification(publiccode: dict[str, Any]) -> None:
    english = publiccode["description"]["en"]
    assert 0 < len(english["shortDescription"]) <= 150
    assert 150 <= len(english["longDescription"]) <= 10000


def test_release_and_licence_match_citation_and_pyproject(publiccode: dict[str, Any]) -> None:
    citation = yaml.safe_load((REPO / "CITATION.cff").read_text(encoding="utf-8"))
    project = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert publiccode["softwareVersion"] == project["version"] == str(citation["version"])
    assert str(publiccode["releaseDate"]) == str(citation["date-released"])
    assert publiccode["legal"]["license"] == project["license"]["text"] == citation["license"]


#: Keys whose values the specification fixes
#: (https://yml.publiccode.tools/schema.core.html).
_ALLOWED: dict[str, frozenset[str]] = {
    "developmentStatus": frozenset(
        {"concept", "development", "beta", "stable", "obsolete"}
    ),
    "softwareType": frozenset({
        "standalone/mobile", "standalone/iot", "standalone/desktop", "standalone/web",
        "standalone/backend", "standalone/other", "addon", "library", "configurationFiles",
    }),
}
_MAINTENANCE_TYPES = frozenset({"internal", "contract", "community", "none"})


def test_fixed_values_are_the_specifications(publiccode: dict[str, Any]) -> None:
    for key, allowed in _ALLOWED.items():
        assert publiccode[key] in allowed, key
    assert publiccode["maintenance"]["type"] in _MAINTENANCE_TYPES


def test_logo_exists_in_the_repository(publiccode: dict[str, Any]) -> None:
    assert (REPO / publiccode["logo"]).is_file()


def test_contacts_name_people_and_publish_no_private_details(
    publiccode: dict[str, Any],
) -> None:
    contacts = publiccode["maintenance"]["contacts"]
    assert contacts
    for contact in contacts:
        assert contact.keys() == {"name"}

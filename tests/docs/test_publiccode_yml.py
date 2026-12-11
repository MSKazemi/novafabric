"""``publiccode.yml`` is complete and agrees with the other metadata files.

An offline check of the keys the version 0 specification requires
(https://publiccodeyml.github.io/v0/) and of the facts the file repeats. It is
not a replacement for the official parser, which fetches URLs.
"""

from __future__ import annotations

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


def test_required_keys_are_present(publiccode: dict[str, Any]) -> None:
    required = {
        "publiccodeYmlVersion",
        "name",
        "url",
        "platforms",
        "developmentStatus",
        "softwareType",
        "description",
        "legal",
        "maintenance",
        "localisation",
    }
    assert required <= publiccode.keys()
    assert publiccode["publiccodeYmlVersion"] == "0"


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


def test_logo_exists_in_the_repository(publiccode: dict[str, Any]) -> None:
    assert (REPO / publiccode["logo"]).is_file()


def test_contacts_name_people_and_publish_no_private_details(
    publiccode: dict[str, Any],
) -> None:
    contacts = publiccode["maintenance"]["contacts"]
    assert contacts
    for contact in contacts:
        assert contact.keys() == {"name"}

"""Variants of the crate metadata name are reserved too (review of the reserved-name fix).

The first fix refused only the exact ``ro-crate-metadata.json``. A capsule file
named ``RO-Crate-Metadata.json`` or ``ro-crate-metadata.json.`` is a distinct
ZIP member, but extracting the archive on macOS or Windows (case-folding file
systems; Windows and Python's ``zipfile`` strip trailing dots) writes it over
the real metadata, which is stored first. ``ro-crate-metadata.jsonld`` is the
RO-Crate 1.0 name that 1.1 readers still accept.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from novafabric.compliance.export.ro_crate import RoCrateReservedNameError, export_ro_crate


@pytest.fixture
def minimal_capsule_dir(minimal_capsule_dir: Path) -> Path:
    """The shared capsule with a redaction proof, without which no export takes it."""
    (minimal_capsule_dir / "redaction-proof.json").write_text("{}")
    return minimal_capsule_dir


@pytest.mark.parametrize(
    "name",
    [
        "RO-Crate-Metadata.json",
        "RO-CRATE-METADATA.JSON",
        "ro-crate-metadata.json.",
        "ro-crate-metadata.json ",
        "ro-crate-metadata.json. .",
        "ro-crate-metadata.jsonld",
        "Ro-Crate-Metadata.JsonLD",
    ],
)
def test_a_variant_of_the_metadata_name_is_refused(
    minimal_capsule_dir: Path, tmp_path: Path, name: str
) -> None:
    (minimal_capsule_dir / name).write_text('{"@graph": []}')
    out = tmp_path / "out.zip"

    with pytest.raises(RoCrateReservedNameError) as info:
        export_ro_crate(minimal_capsule_dir, out)

    assert repr(name) in str(info.value)
    assert not out.exists()


def test_the_error_names_the_capsule_dir_not_its_absolute_path(
    minimal_capsule_dir: Path, tmp_path: Path
) -> None:
    # The serve route returns this message in its 422 body.
    (minimal_capsule_dir / "ro-crate-metadata.json").write_text("{}")
    with pytest.raises(RoCrateReservedNameError) as info:
        export_ro_crate(minimal_capsule_dir, tmp_path / "out.zip")
    message = str(info.value)
    assert minimal_capsule_dir.name in message
    assert str(minimal_capsule_dir.parent) not in message


@pytest.mark.parametrize(
    "name",
    ["ro-crate-metadata.json.bak", "my-ro-crate-metadata.json", "ro-crate-metadata", "x.json"],
)
def test_names_that_only_resemble_it_still_export(
    minimal_capsule_dir: Path, tmp_path: Path, name: str
) -> None:
    (minimal_capsule_dir / name).write_text("{}")
    out = tmp_path / "out.zip"

    export_ro_crate(minimal_capsule_dir, out)

    with zipfile.ZipFile(out) as zf:
        names = zf.namelist()
    assert name in names
    assert names.count("ro-crate-metadata.json") == 1


def test_a_variant_inside_the_seal_dir_is_not_reserved(
    minimal_capsule_dir: Path, tmp_path: Path
) -> None:
    (minimal_capsule_dir / "seal").mkdir()
    (minimal_capsule_dir / "seal" / "RO-Crate-Metadata.json").write_text("{}")
    out = tmp_path / "out.zip"

    export_ro_crate(minimal_capsule_dir, out)

    with zipfile.ZipFile(out) as zf:
        assert "seal/RO-Crate-Metadata.json" in zf.namelist()

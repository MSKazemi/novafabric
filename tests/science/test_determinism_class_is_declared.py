"""A reproducibility receipt's determinism class is what the operator declared.

Nothing in a receipt measures it: building and verifying one hashes digests and re-executes
nothing. The class is labelled as declared in the output, the docs and the help; a stored
receipt from before the label still reads and verifies unchanged; and no verification result
reads a declared class, or a verified receipt, as measured reproducibility.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.science import digest_node
from novafabric.science.reproducibility import (
    ReproducibilityReceipt,
    build_receipt,
    verify_receipt,
)

from .conftest import FULL_RECEIPT

runner = CliRunner()
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "science-provenance"


def _flat(text: str) -> str:
    return " ".join(text.split())


def _complete(**kw: Any) -> ReproducibilityReceipt:
    return build_receipt(
        environment_digest=digest_node("env"),
        seeds=[1],
        data_digest=digest_node("data"),
        code_digest=digest_node("code"),
        **kw,
    )


# --- the receipt says the class is declared ---------------------------------------------------


def test_a_declared_class_is_recorded_as_declared() -> None:
    receipt = _complete(determinism_class="bitwise")
    assert receipt.determinism_basis == "declared"
    assert receipt.model_dump(mode="json", exclude_none=True)["determinism_basis"] == "declared"


def test_no_declaration_records_no_basis() -> None:
    receipt = _complete()
    assert receipt.determinism_class == "undeclared"
    assert receipt.determinism_basis is None


def test_a_stored_basis_other_than_declared_is_refused() -> None:
    blob = _complete(determinism_class="bitwise").model_dump(mode="json", exclude_none=True)
    for value in ("measured", "verified", ""):
        with pytest.raises(ValidationError):
            ReproducibilityReceipt.model_validate({**blob, "determinism_basis": value})


def test_the_basis_does_not_change_the_bound_root() -> None:
    receipt = _complete(determinism_class="bitwise")
    without = receipt.model_copy(update={"determinism_basis": None})
    assert receipt.bound_root == without.bound_root == receipt.recompute_root()
    assert verify_receipt(without).sealed_into_root


# --- a declared class never counts as measured ------------------------------------------------


@pytest.mark.parametrize("declared", ["bitwise", "statistical", "nondeterministic", "undeclared"])
def test_verification_never_reads_the_class_as_measured(declared: str) -> None:
    result = verify_receipt(_complete(determinism_class=declared))  # type: ignore[arg-type]
    assert result.sealed_into_root and result.ok
    assert result.determinism_measured is False
    assert result.re_executed is False and result.reproducible_in_fact is None
    assert result.determinism_basis == ("undeclared" if declared == "undeclared" else "declared")
    dumped = result.model_dump(mode="json")
    assert dumped["determinism_measured"] is False


def test_a_receipt_stored_before_the_label_reads_and_verifies_unchanged() -> None:
    blob = json.loads((FIXTURES / "valid-receipt.json").read_text())
    assert "determinism_basis" not in blob
    receipt = ReproducibilityReceipt.model_validate(blob)
    assert receipt.model_dump(mode="json", exclude_none=True) == blob
    result = verify_receipt(receipt)
    assert result.ok and result.determinism_measured is False
    if receipt.determinism_class != "undeclared":
        assert result.determinism_basis == "declared"


def test_a_label_cannot_be_dropped_to_make_a_class_look_measured() -> None:
    """Verification derives the basis from the class, not from the stored label."""
    receipt = _complete(determinism_class="bitwise").model_copy(
        update={"determinism_basis": None}
    )
    assert verify_receipt(receipt).determinism_basis == "declared"


# --- the outputs say so -------------------------------------------------------------------------


def _build(capsule: Path, *extra: str) -> tuple[int, str]:
    result = runner.invoke(
        app,
        ["science", "receipt", "build", "--capsule", str(capsule),
         "--env", digest_node("env"), "--seed", "1", "--determinism", "bitwise", *extra],
    )  # fmt: skip
    return result.exit_code, result.output


def test_the_build_output_says_the_class_is_declared(
    capsule_factory: Callable[..., Path],
) -> None:
    code, out = _build(capsule_factory())
    assert code == 0, out
    assert "determinism_class: bitwise" in out
    assert "declared by the operator, not measured" in _flat(out)


def test_the_build_json_says_the_class_is_declared(capsule_factory: Callable[..., Path]) -> None:
    code, out = _build(capsule_factory(), "--json")
    assert code == 0, out
    body = json.loads(out[out.index("{"): out.rindex("}") + 1])
    assert body["determinism_class"] == "bitwise"
    assert body["determinism_basis"] == "declared"


def test_the_verify_output_says_the_class_is_declared(
    capsule_factory: Callable[..., Path],
) -> None:
    capsule = capsule_factory(receipt_kwargs=FULL_RECEIPT)
    result = runner.invoke(app, ["science", "receipt", "verify", "--capsule", str(capsule)])
    assert result.exit_code == 0, result.output
    assert "not measured" in _flat(result.output)


def test_the_help_says_the_class_is_declared() -> None:
    out = runner.invoke(app, ["science", "receipt", "build", "--help"]).output
    out = _flat("".join(" " if c in "│╭╮╰╯─" else c for c in out))
    assert "declared by the operator" in out and "not measured" in out


def test_the_rocrate_description_says_the_class_is_declared() -> None:
    from novafabric.science.fair_rocrate import receipt_description

    text = receipt_description(_complete(determinism_class="bitwise"))
    assert "determinism_class=bitwise" in text
    assert "declared by the operator, not measured" in text


# --- no consumer reads the class as a measurement ----------------------------------------------


def test_only_the_science_export_and_cli_read_the_receipt() -> None:
    """The receipt is not an input to any gate, safety case or attestation: a new reader of
    ``receipt_from_capsule`` has to take the same care and extend this list on purpose."""
    root = Path(__file__).resolve().parents[2] / "src" / "novafabric"
    readers = {
        p.relative_to(root).as_posix()
        for p in root.rglob("*.py")
        if "receipt_from_capsule" in p.read_text() or "reproducibility_receipt" in p.read_text()
    }
    allowed = {
        "science/reproducibility.py",
        "science/fair_rocrate.py",
        "science/__init__.py",
        "science/lab.py",
        "science/provenance.py",
        "cli/science.py",
    }
    assert readers <= allowed, sorted(readers - allowed)

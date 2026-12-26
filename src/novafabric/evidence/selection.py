"""What an Evidence Bundle says it leaves out (experimental).

A bundle that holds some of the runs in scope verifies like one that holds them all, so
the hand-over has to say which it is. ``selection.json`` lists every run its producer put
in scope: the ones the bundle holds and the ones it leaves out, with the counts. The signed
members statement covers the file like every other member, so removing or editing it fails
verification, offline and with the signer's public key only.

It is a bundle file, not a ``manifest.json`` field, for the reason ``curation.json`` is one:
the manifest schema refuses unknown fields, and a person who opens the ZIP can read a file.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from novafabric._decode_error import without_document
from novafabric._safe_path import UnsafePathSegmentError, require_path_segment

SELECTION_FILENAME: Final = "selection.json"
SELECTION_KIND: Final = "https://novafabric.ai/evidence-bundle-selection/v0"
#: Far under the verifier's limits on one parsed document, so a bundle that can be built
#: can be verified.
MAX_LISTED_RUNS: Final = 100_000

#: How far the exporter's own words about the export go. Signed as is: a verifier refuses
#: a declaration that claims more for them.
STATED_NOT_CHECKED: Final = "stated by the exporter, not checked"
MAX_STATED_CHARS: Final = 200

#: Written with the lists, so the limits travel with the claim.
DOES_NOT_PROVE: Final = (
    "that the list is every run that happened: the exporter wrote it",
    "why a run was left out, or that the runs held are representative",
    "that the export was authorized: export_statement is the exporter's own words",
    "that the runs belong to one tenant",
    "that any control is met: this is supporting evidence only",
)

#: Said of a bundle with a signed ``curation.json`` and no ``selection.json``.
CURATED_NOTE: Final = (
    "Curated set: an operator picked these runs (curation.json); the bundle does not say "
    "that it holds every run"
)


class SelectionError(ValueError):
    """The runs in scope cannot be declared, or a declaration is not one."""


class RepeatedKeyError(ValueError):
    """A JSON object names a member twice."""


class SelectionCounts(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    listed: int
    held: int
    left_out: int


class ExportStatement(BaseModel):
    """Who exported, and under which authority, in the exporter's words. ``None``: not stated."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    exported_by: str | None
    authority: str | None
    basis: Literal["stated by the exporter, not checked"]


class BundleSelection(BaseModel):
    """``selection.json``. An unknown field is refused: it could say something was left out."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    kind: Literal["https://novafabric.ai/evidence-bundle-selection/v0"]
    counts: SelectionCounts
    held_run_ids: list[str]
    left_out_run_ids: list[str]
    export_statement: ExportStatement
    does_not_prove: list[str]

    @property
    def partial(self) -> bool:
        return bool(self.left_out_run_ids)

    def note(self) -> str:
        """One line for a reader. It holds counts only, never text from the bundle."""
        c = self.counts
        if self.partial:
            return (
                f"PARTIAL hand-over: this bundle holds {c.held} of the {c.listed} runs its "
                f"producer listed; {c.left_out} left out"
            )
        return (
            f"This bundle holds all {c.listed} runs its producer listed; it does not show that "
            "the list is every run"
        )

    def problems(self, signed_run_ids: Sequence[str]) -> list[str]:
        """Why the declaration contradicts itself or the runs the bundle signs."""
        held, left_out = self.held_run_ids, self.left_out_run_ids
        problems = []
        if any(n > 1 for n in Counter([*held, *left_out]).values()):
            problems.append(f"{SELECTION_FILENAME} lists a run twice")
        if set(held) != set(signed_run_ids):
            problems.append(
                f"the runs {SELECTION_FILENAME} says are held are not the runs the bundle signs"
            )
        if (self.counts.held, self.counts.left_out, self.counts.listed) != (
            len(held),
            len(left_out),
            len(held) + len(left_out),
        ):
            problems.append(f"the counts in {SELECTION_FILENAME} do not match its lists")
        return problems

    def to_json(self) -> str:
        return json.dumps(self.model_dump(mode="json"), indent=2, sort_keys=True)


def state_export(exported_by: str | None, authority: str | None) -> ExportStatement:
    """The exporter's own words, bounded. Nothing here looks up a person or a permission.

    Raises:
        SelectionError: a text is empty, too long, not one printable line, or looks like it
            holds a secret (it goes to the recipient as it is).
    """
    from novafabric.capture.secrets import scan_text_rule_ids  # noqa: PLC0415

    for name, text in (("exported by", exported_by), ("authority", authority)):
        if text is None:
            continue
        if not text.strip() or len(text) > MAX_STATED_CHARS or not text.isprintable():
            raise SelectionError(
                f"the {name!r} text must be one printable line of 1 to {MAX_STATED_CHARS} "
                "characters"
            )
        if rules := scan_text_rule_ids(text):
            raise SelectionError(
                f"the {name!r} text looks like it holds a secret ({', '.join(rules)})"
            )
    return ExportStatement(
        exported_by=exported_by, authority=authority, basis=STATED_NOT_CHECKED
    )


def declare_selection(
    population: Sequence[str],
    held: Sequence[str],
    *,
    exported_by: str | None = None,
    authority: str | None = None,
) -> BundleSelection:
    """The declaration of a bundle that holds *held* out of *population*.

    Raises:
        SelectionError: the list is empty, too long, repeats a run or holds something that
            is no run ID, a held run is not in it, or :func:`state_export` refuses a text.
    """
    statement = state_export(exported_by, authority)
    if not population:
        raise SelectionError("the list of runs in scope is empty")
    if len(population) > MAX_LISTED_RUNS:
        raise SelectionError(f"the list of runs in scope is longer than {MAX_LISTED_RUNS}")
    for run_id in population:
        try:
            require_path_segment(run_id, "run_id")
        except UnsafePathSegmentError as exc:
            raise SelectionError(f"not a run ID in the list of runs in scope: {exc}") from exc
    if repeated := [r for r, n in Counter(population).items() if n > 1]:
        raise SelectionError(f"the list of runs in scope holds {repeated[0]!r} twice")
    if outside := sorted(set(held) - set(population)):
        raise SelectionError(
            f"run {outside[0]!r} is not in the list of runs in scope; nothing was exported"
        )
    left_out = sorted(set(population) - set(held))
    return BundleSelection(
        kind=SELECTION_KIND,
        counts=SelectionCounts(
            listed=len(population), held=len(held), left_out=len(left_out)
        ),
        held_run_ids=sorted(held),
        left_out_run_ids=left_out,
        export_statement=statement,
        does_not_prove=list(DOES_NOT_PROVE),
    )


def parse_selection(data: bytes) -> BundleSelection:
    """``selection.json`` as this version reads it. The caller bounds its size.

    Raises:
        SelectionError: not JSON, or not a declaration this version knows.
    """
    try:
        value: Any = json.loads(data, object_pairs_hook=_unique_keys)
        return BundleSelection.model_validate(value)
    except ValidationError as exc:
        # Pydantic's own text quotes the input, which is the bundle's.
        raise SelectionError(
            f"{SELECTION_FILENAME} is not a declaration this version reads "
            f"({exc.error_count()} problem(s))"
        ) from exc
    except (ValueError, RecursionError) as exc:
        raise SelectionError(f"{SELECTION_FILENAME} is not valid JSON") from without_document(exc)


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    # Two readers may keep different ones of a repeated key.
    if len({key for key, _ in pairs}) != len(pairs):
        raise RepeatedKeyError("a key is repeated")
    return dict(pairs)


def readme_section(selection: BundleSelection) -> str:
    """What README.md says first, for a reader or a verifier that does not know the file."""
    return (
        f"{selection.note()}.\n"
        f"{SELECTION_FILENAME} names every run on that list. To check it, after the steps\n"
        "below: its digest is in `members` (step 6), `held_run_ids` are exactly the run_ids\n"
        "of the verified run statements, no run is listed twice, and the counts match the\n"
        "lists. `export_statement` is the exporter's own words; nobody checked them.\n"
        "A verifier that does not know this file may print PASSED and not mention it.\n"
        "\n"
    )

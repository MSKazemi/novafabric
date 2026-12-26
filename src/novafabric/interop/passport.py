"""Portable agent-passport projection (ADR-0149 / NF-179).

A pure projection — like the AIBOM / PROV-JSON exporters — that gathers the identity,
lineage, AIBOM, eval-card, package, and delegation references NovaFabric already produces
for an agent into a single portable **passport document**, verifiable offline as
``green`` / ``amber`` / ``red``:

* ``green`` — every passport component is present and resolvable (carried as a ref),
* ``amber`` — the identity anchor exists but a component is absent, or a component is
  **opaque** (present but unattestable, e.g. an opaque lineage ancestor),
* ``red`` — the identity anchor is absent, so there is no basis for a passport.

The passport **MUST NOT** claim ancestry NovaFabric cannot attest: an opaque ancestor is
reported ``amber``, never dressed up as ``green``. Each component carries a ref/digest only,
never the component body.

This first slice emits the **unsigned** projection (``signed=False``); binding it through
the shipped seal path into a signed, portable ``agent-passport.json`` is a documented
follow-on. The collector that reads these refs from a sealed capsule is likewise a follow-on
— this slice takes the refs as input.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import Enum

from pydantic import BaseModel, model_validator

#: The passport components NovaFabric projects, in a stable render order.
PASSPORT_COMPONENTS: tuple[str, ...] = (
    "identity",
    "lineage",
    "aibom",
    "card",
    "package",
    "delegation",
)

#: The anchor component: without it there is no basis for a passport.
_ANCHOR = "identity"


class ComponentState(str, Enum):
    present = "present"
    absent = "absent"
    opaque = "opaque"


class PassportStatus(str, Enum):
    green = "green"
    amber = "amber"
    red = "red"


class PassportComponent(BaseModel):
    name: str
    state: ComponentState
    ref: str | None = None  # digest/ref when present — never the component body


class PassportDocument(BaseModel):
    agent_ref: str
    components: list[PassportComponent]
    status: PassportStatus
    signed: bool = False  # unsigned projection; seal-path signing is a follow-on
    # Intentionally NO valid/trusted/certified/verdict field beyond the honest status.

    @model_validator(mode="after")
    def _components_are_well_formed(self) -> PassportDocument:
        """Refuse a component list ``build_passport`` could not have produced.

        ``nova passport verify`` re-derives the status from this list, so an entry it would
        have to skip or guess at is an error, not a silent drop: an unknown or repeated
        name, a ``present`` component without a non-empty ref, or an ``absent``/``opaque``
        component carrying one. The *status* is deliberately not checked here: a document
        whose status disagrees with its components must load so ``verify`` can report it.
        A component that is not listed at all reads as ``absent``.
        """
        names = [c.name for c in self.components]
        unknown = sorted(set(names) - set(PASSPORT_COMPONENTS))
        if unknown:
            raise ValueError(f"unknown passport component(s): {', '.join(unknown)}")
        repeated = sorted({n for n in names if names.count(n) > 1})
        if repeated:
            raise ValueError(f"passport component(s) listed more than once: {', '.join(repeated)}")
        for c in self.components:
            if c.state is ComponentState.present and not (c.ref or "").strip():
                raise ValueError(f"passport component {c.name} is present without a ref")
            if c.state is not ComponentState.present and c.ref is not None:
                raise ValueError(
                    f"passport component {c.name} is {c.state.value} but carries a ref"
                )
        return self


#: The most components that are read of a passport document. A valid one lists at most
#: the six of :data:`PASSPORT_COMPONENTS`; the check for repeats grows with the square.
MAX_LISTED_COMPONENTS = 64


class PassportVerification(BaseModel):
    """What re-deriving a passport's status from its component list found."""

    agent_ref: str
    recorded_status: PassportStatus
    recomputed_status: PassportStatus
    #: The recorded status follows from the listed components. Nothing more is checked.
    consistent: bool
    components: list[PassportComponent]
    #: Always ``False``: no signature is checked and no component ref is resolved.
    signature_checked: bool = False
    refs_resolved: bool = False


def verify_passport_document(document: Mapping[str, object]) -> PassportVerification:
    """Re-derive the status of a parsed passport document.

    Raises:
        ValueError: it is not a passport document.
    """
    listed = document.get("components")
    if isinstance(listed, list) and len(listed) > MAX_LISTED_COMPONENTS:
        raise ValueError(f"more than {MAX_LISTED_COMPONENTS} passport components are listed")
    recorded = PassportDocument.model_validate(dict(document))
    present = {
        c.name: c.ref
        for c in recorded.components
        if c.state is ComponentState.present and c.ref is not None
    }
    opaque = [c.name for c in recorded.components if c.state is ComponentState.opaque]
    # PassportDocument's validator already refuses every list build_passport would
    # reject; its ValueError covers the two ever drifting apart.
    recomputed = build_passport(agent_ref=recorded.agent_ref, present=present, opaque=opaque)
    return PassportVerification(
        agent_ref=recomputed.agent_ref,
        recorded_status=recorded.status,
        recomputed_status=recomputed.status,
        consistent=recomputed.status is recorded.status,
        components=recomputed.components,
    )


def build_passport(
    *,
    agent_ref: str,
    present: Mapping[str, str] = {},
    opaque: Sequence[str] = (),
) -> PassportDocument:
    """Project the passport components NovaFabric can attest into one portable document.

    ``present`` maps a passport-component name to its ref/digest; ``opaque`` names
    components that exist but cannot be attested (e.g. an opaque lineage ancestor). A
    component in neither is ``absent``. The status is ``red`` when the identity anchor is
    absent, ``green`` when every component is present, else ``amber`` — the honest verdict
    for a missing or opaque component. Never claims ancestry NovaFabric cannot attest.
    """
    opaque_set = set(opaque)
    unknown = (set(present) | opaque_set) - set(PASSPORT_COMPONENTS)
    if unknown:
        raise ValueError(f"unknown passport component(s): {', '.join(sorted(unknown))}")
    empty = sorted(name for name, ref in present.items() if not str(ref).strip())
    if empty:
        # "present" means carried as a ref; "" is not one (review misc-2-12).
        raise ValueError(f"passport component(s) present with an empty ref: {', '.join(empty)}")
    both = set(present) & opaque_set
    if both:
        raise ValueError(
            f"component(s) both present and opaque: {', '.join(sorted(both))}"
        )

    components: list[PassportComponent] = []
    for name in PASSPORT_COMPONENTS:
        if name in opaque_set:
            state, ref = ComponentState.opaque, None
        elif name in present:
            state, ref = ComponentState.present, present[name]
        else:
            state, ref = ComponentState.absent, None
        components.append(PassportComponent(name=name, state=state, ref=ref))

    by_name = {c.name: c for c in components}
    if by_name[_ANCHOR].state is ComponentState.absent:
        status = PassportStatus.red
    elif all(c.state is ComponentState.present for c in components):
        status = PassportStatus.green
    else:
        status = PassportStatus.amber

    return PassportDocument(agent_ref=agent_ref, components=components, status=status)

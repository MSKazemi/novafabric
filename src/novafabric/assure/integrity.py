"""ADR-0336 D3: do a sealed capsule's evidence digests still match its files?

The same ADR-0251 binding comparison ``nova verify`` runs, and nothing else: the
signature, the signer and the transparency log are **not** checked, so no result
here says a seal verifies.
"""

from __future__ import annotations

from pathlib import Path

from novafabric._oneline import PATH_LIMIT, one_line
from novafabric.assure.models import FAILING_INTEGRITY, IntegrityState

#: Most differences named one by one; the rest are counted.
_MAX_REASONS = 10


def check_integrity(capsule_dir: Path) -> tuple[IntegrityState, list[str]]:
    """``(state, one line per difference)`` for *capsule_dir*. Never raises."""
    try:
        from novafabric.trust.novaseal.capsule_verify import capsule_digest_binding

        binding = capsule_digest_binding(capsule_dir)
    except Exception as exc:  # noqa: BLE001 — a check that cannot run is not a match
        return "unverifiable", [f"the digest check did not run ({type(exc).__name__})"]
    if binding is None:
        return "unsealed", []
    if binding.ok:
        return ("digests_match" if binding.digests_present else "no_digests"), []
    reasons = [one_line(r, PATH_LIMIT) for r in binding.failure_reasons()]
    if len(reasons) > _MAX_REASONS:
        reasons[_MAX_REASONS:] = [f"and {len(reasons) - _MAX_REASONS} more"]
    compared = binding.manifest_present or binding.digests_present
    state: IntegrityState = "digest_mismatch" if compared else "unverifiable"
    assert state in FAILING_INTEGRITY
    return state, reasons

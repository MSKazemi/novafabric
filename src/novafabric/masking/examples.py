"""Reference maskers (ADR-0135) — stdlib/regex only, offline, Tier-A.

``EmailMasker`` is the canonical example of the masker plugin contract.
It ships registered under the ``novafabric.maskers`` entry-point group as
``novafabric-email`` and is also reachable by dotted import path::

    # .novafabric/masking.yaml
    masking:
      enabled: true
      maskers:
        - id: novafabric-email                          # entry-point name
        # or:
        - id: novafabric.masking.examples:EmailMasker   # dotted import path
          config:
            replacement: "[MASKED:email]"

Use it as the template for org-specific maskers: declare ``masker_id``,
``masker_version``, ``pattern_ids``; keep ``mask()`` pure, deterministic,
and offline; return ``UNCHANGED`` to decline.
"""
from __future__ import annotations

import re

from novafabric.masking._models import UNCHANGED, MaskContext, MaskField, _Unchanged

# Same linear-time shape as the cap-001 detector's EMAIL pattern (compliance-privacy-07).
_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,24}"
)

_DEFAULT_REPLACEMENT = "[MASKED:email]"


class EmailMasker:
    """Mask RFC-5322-shaped email addresses inside a string value.

    Pure and deterministic: the same value always yields the same output.
    The replacement marker is configurable via ``config.replacement`` in
    ``masking.yaml`` (surfaced as ``context.masker_config``).
    """

    masker_id = "novafabric-email"
    masker_version = "1"
    pattern_ids = ("email-address",)

    def mask(
        self, field: MaskField, value: str, context: MaskContext
    ) -> str | _Unchanged:
        replacement = str(
            context.masker_config.get("replacement", _DEFAULT_REPLACEMENT)
        )
        # A callable, not the string: ``re.sub`` reads a string replacement as a
        # template, so ``\g<0>`` would re-insert the address (recorded as masked)
        # and a stray backslash would raise on every value.
        masked = _EMAIL_RE.sub(lambda _m: replacement, value)
        if masked == value:
            return UNCHANGED
        return masked

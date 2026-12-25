"""The offline commands the Trust Center shows, for the tests that run them.

They are listed in ``tests/fixtures/dashboard/trust-commands.json``, with ``{artifact}``
where the capsule directory or the bundle goes. ``ui/dashboard/tests/unit/trust-commands-
fixture.test.ts`` fails when the page (``trust/checks.ts``) writes anything else.
"""

from __future__ import annotations

import json
import shlex
from collections.abc import Mapping
from pathlib import Path

_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "dashboard" / "trust-commands.json"

#: Command key -> the line, as it is displayed.
TEMPLATES: dict[str, str] = json.loads(_FIXTURE.read_text(encoding="utf-8"))


def displayed_argv(
    template: str, artifact: Path, fill: Mapping[str, Path] | None = None
) -> list[str]:
    """*template* as arguments for the in-process CLI (``nova`` dropped), its gaps filled."""
    assert template.count("{artifact}") == 1, template
    words = shlex.split(template)
    assert words[0] == "nova", words
    values = {"{artifact}": artifact, **(fill or {})}
    argv = [str(values.get(word, word)) for word in words[1:]]
    assert not any(word.startswith("<") for word in argv), f"unfilled placeholder in {argv}"
    return argv

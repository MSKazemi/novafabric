"""The look-ahead that makes a secret rule fast never changes what it matches."""

from __future__ import annotations

import re

from novafabric.capture.secrets import _RULES

#: rule id -> samples; each key is built from pieces so no literal key is in the tree.
_SAMPLES = {
    "aws-access-key-id": [p + "ABCDEFGH23456723" for p in ("AK" + "IA", "AS" + "IA", "A3" + "TX")],
    "aws-secret-access-key": [
        name + "=" + "aB3/" * 10
        for name in ("aws_secret_access_key", "SecretAccessKey", "\u017fecret_access_key")
    ],
    "github-token": ["gh" + c + "_" + "aB3d" * 9 for c in "pousr"],
    "github-fine-grained-pat": ["github" + "_pat_" + "aB3d" * 8],
    "cohere-api-key": ["aB3dE5gH" * 5],
    "together-api-key": ["0123456789abcdef" * 4],
    "mistral-api-key": ["aB3dE5gH" * 4],
    "bearer-token": [
        "Authorization: Bearer " + "aB3dE5gH9",
        "bearer " + "aB3dE5gH" * 3,
    ],
}
_BEFORE = ("", " ", "x", "_", "\\n", "\x1b[31m", "sha256:", "key=")


def _without_guard(pattern: str) -> str:
    """*pattern* without its leading ``(?=...)`` group."""
    assert pattern.startswith("(?="), pattern[:40]
    depth, i, in_class = 0, 0, False
    while True:
        c = pattern[i]
        if c == "\\":
            i += 2
            continue
        if in_class:
            in_class = c != "]"
        elif c == "[":
            in_class = True
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return pattern[i + 1 :]
        i += 1


def test_each_guarded_rule_matches_exactly_what_it_matches_unguarded() -> None:
    rules = {str(r["id"]): r["pattern"] for r in _RULES}
    for rule_id, samples in _SAMPLES.items():
        guarded = rules[rule_id]
        plain = re.compile(_without_guard(guarded.pattern), guarded.flags)
        hits = 0
        for sample in samples:
            for before in _BEFORE:
                for after in ("", " tail", "0", "="):
                    text = before + sample + after
                    want = [m.span() for m in plain.finditer(text)]
                    assert [m.span() for m in guarded.finditer(text)] == want, (rule_id, text)
                    hits += len(want)
        assert hits, rule_id  # the samples really do exercise the rule

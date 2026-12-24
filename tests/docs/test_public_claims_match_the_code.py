"""The public claim surfaces say only what the code does (brand claim matrix).

The README, ``llms.txt``, the press kit, ``CITATION.cff``, ``.zenodo.json``, the GitHub
Action and the Claude Code plugin are copied verbatim by search engines, answer engines,
journalists and package indexes. On 2026-10-09 they still carried claims the code had
outgrown or never met, each one copied from a file that had been fixed elsewhere:

* "secret-redacted Run Capsules" in ``CITATION.cff`` and ``.zenodo.json``, and
  "proof no secrets leaked" next to ``redaction-proof.json``. The scanner matches
  known key formats; it cannot prove no secret remains.
* "four replay modes" in ``CITATION.cff``, ``.zenodo.json`` and the README comparison
  table, while ``ReplayFlags.mode`` has had five since ``intervention`` landed.
* "signed Run Capsules" in the plugin. Capture seals only once a signing profile is
  configured (``capture/orchestrator.py::_seal_capsule``; ADR-0301 keeps it opt-in).
* "14 API-key and token rules" in the README after the rule pack grew to 18.

Each check below reads the number or the property from the code, so the next change
to the code fails here instead of drifting in public.
"""

from __future__ import annotations

import re
import tomllib
import typing
from pathlib import Path

import pytest
import yaml

from novafabric.capture import secrets
from novafabric.replay._flags import ReplayFlags

REPO = Path(__file__).resolve().parents[2]

#: Files whose wording is copied verbatim by third parties.
CLAIM_SURFACES: tuple[str, ...] = (
    "README.md",
    "llms.txt",
    "CITATION.cff",
    ".zenodo.json",
    "pyproject.toml",
    "docs/press-kit.md",
    "docs/faq.md",
    "docs/getting-started.md",
    "docs/concepts.md",
    "docs/comparison.md",
    "docs/tutorials/novafabric-vs-langfuse.md",
    "docs/for-researchers.md",
    "docs/architecture/replay-modes.md",
    "docs/architecture/sealing-and-verification.md",
    "docs/tutorials/prove-a-run-to-an-auditor.md",
    "docs/tutorials/why-novafabric.md",
    "docs/user-guide.md",
    "examples/capsules/README.md",
    ".github/actions/capture/action.yml",
    ".claude-plugin/marketplace.json",
    "integrations/claude-plugin/README.md",
    "integrations/claude-plugin/.claude-plugin/plugin.json",
    "integrations/claude-plugin/skills/novafabric-instrument/SKILL.md",
    "integrations/claude-plugin/skills/novafabric-deploy/SKILL.md",
    "integrations/claude-plugin/skills/novafabric-audit/SKILL.md",
    "integrations/claude-plugin/skills/novafabric-debug/SKILL.md",
)

#: Claims the code does not support. A phrase inside double quotes is a quotation
#: (the press kit lists the wording *not* to use), so a leading quote exempts it.
BANNED: dict[str, re.Pattern[str]] = {
    "secret-redacted as a capsule property": re.compile(r'(?<!")\bsecret-redacted\b', re.I),
    "proof that no secret remains": re.compile(
        r"(?<!not\s)(?:proof|proves?)\s+(?:that\s+)?no\s+secrets?\s+(?:leaked|appear|remain)",
        re.I,
    ),
    "a stale replay-mode count": re.compile(
        r"\b(?:four|4)\s+(?:explicit\s+)?(?:replay\s+)?modes\b(?!\s+of)", re.I
    ),
    "default signing of capsules": re.compile(
        r'(?<!")\bsigned,?\s+(?:replayable,?\s+|verifiable,?\s+)*(?:Run\s+)?Capsules?\b', re.I
    ),
    "unscoped flight-simulator replay": re.compile(
        r"flight\s+simulator|re-fl(?:y|ies)\s+the\s+route", re.I
    ),
    "a redaction proof presented as intact evidence": re.compile(
        r"redaction\s+proof\s+intact", re.I
    ),
    "deterministic re-execution": re.compile(r"re-?execut\w*\s+deterministically", re.I),
    "a secret-scan record presented as proof": re.compile(
        r"proof\s+that\s+(?:secret\s+)?scann?ing\s+ran", re.I
    ),
    "MCP tool serving stated without its release": re.compile(
        r"only\s+MCP\s+tool\s+calls\s+are\s+substituted", re.I
    ),
    # A model call on a surface the engine cannot serve (e.g. a local Ollama server) runs
    # live while the report can still say "0 live" (reproduced 2026-11-22), so the unscoped
    # claim is false. Scope it to the supported surfaces instead.
    "an unscoped 'no live model call' replay claim": re.compile(
        r'(?<!")\bno\s+live\s+model\s+calls?\b', re.I
    ),
    # ``mocked`` replay runs unintercepted tools, and unlisted model servers, live.
    "mocked replay promised without keys or network": re.compile(
        r"without\s+your\s+API\s+keys\s+and\s+without\s+network", re.I
    ),
    "unsupported calls said never to reach the network": re.compile(
        r"unsupported\s+call\s+fails\s+the\s+replay\s+instead\s+of\s+reaching", re.I
    ),
    "workload re-execution promised offline": re.compile(
        r"re-?runs\s+it\s+offline|validate,\s+replay,\s+diff,?\s+and\s*$", re.I
    ),
    "core workflow promised offline": re.compile(
        r"core\s+workflow\s+\(capture,\s+validate,\s+replay|core\s+features\s+work\s+fully\s+offline",
        re.I,
    ),
    "a stale count of five modes": re.compile(r"\bfive\s+honest\b|\bfive\s+replay\s+modes\b", re.I),
    "replay said to need no network, ever": re.compile(r"require\s+no\s+network,\s+ever", re.I),
    "only intervention said to write a capsule": re.compile(
        r"only\s+(?:an\s+|the\s+experimental\s+)?`intervention`\s+(?:replay\s+|mode\s+)?also\s+writes", re.I
    ),
    "a signature or anchor called non-repudiation": re.compile(
        r"non-repudiation\s+binding|cryptographic\s+non-repudiation", re.I
    ),
    "every model call said to be captured": re.compile(
        r"captures\s+every\s+(?:LLM|model)\s+(?:round-trip|call)", re.I
    ),
    # ``nova server --backend postgres`` leaves the /v0 data in SQLite
    # (``server/deps.py:get_db_path``) and an upload adds no row-level-secured row.
    "server data said to be in Postgres": re.compile(
        r"writes\s+to\s+your\s+own\s+Postgres|Postgres\s+for\s+row-level\s+security"
        r"|on\s+SQLite\s+or\s+Postgres|SQLite\s+by\s+default\s+or\s+Postgres",
        re.I,
    ),
    "a scan record said to show that no secret leaked": re.compile(
        r"show\s+that\s+no\s+secret\s+leaked", re.I
    ),
}


def _lines(rel: str) -> list[str]:
    return (REPO / rel).read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize("label", sorted(BANNED))
def test_no_claim_surface_makes_an_unsupported_claim(label: str) -> None:
    pattern = BANNED[label]
    offenders = [
        f"{rel}:{number}: {line.strip()[:120]}"
        for rel in CLAIM_SURFACES
        for number, line in enumerate(_lines(rel), 1)
        if pattern.search(line)
    ]
    # A claim can straddle two wrapped lines: search each surface whole as well.
    offenders += [
        f"{rel}: (wrapped)"
        for rel in CLAIM_SURFACES
        if pattern.search(" ".join(" ".join(_lines(rel)).split()))
        and not any(pattern.search(line) for line in _lines(rel))
    ]
    assert not offenders, f"{label}:\n" + "\n".join(offenders)


def test_no_public_doc_promises_offline_or_call_free_replay() -> None:
    """Every public doc, not only the listed claim surfaces. Release notes are history."""
    labels = (
        "an unscoped 'no live model call' replay claim",
        "workload re-execution promised offline",
        "core workflow promised offline",
        "a stale count of five modes",
        "replay said to need no network, ever",
        "only intervention said to write a capsule",
        "a signature or anchor called non-repudiation",
        "every model call said to be captured",
        "server data said to be in Postgres",
        "a scan record said to show that no secret leaked",
    )
    documents = [
        path.relative_to(REPO).as_posix()
        for folder in ("docs", "examples")
        for path in sorted((REPO / folder).rglob("*.md"))
        if "releases" not in path.relative_to(REPO).parts
    ]
    offenders = [
        f"{rel}:{number}: {line.strip()[:120]}"
        for rel in documents
        for number, line in enumerate(_lines(rel), 1)
        if any(BANNED[label].search(line) for label in labels)
    ]
    # Prose wraps, so a claim can straddle two lines: search each document whole as well.
    offenders += [
        f"{rel}: (wrapped) {label}"
        for rel in documents
        for label in labels
        if BANNED[label].search(" ".join(" ".join(_lines(rel)).split()))
        and not any(BANNED[label].search(line) for line in _lines(rel))
    ]
    assert not offenders, "\n".join(offenders)


def test_the_replay_pages_say_what_re_executing_a_workload_can_do() -> None:
    """Checking evidence is offline; re-running a workload is not safe or offline by itself."""
    warning = "can run external code, access the network, incur costs and produce side effects"
    for rel in ("docs/for-researchers.md", "docs/architecture/replay-modes.md"):
        assert warning in " ".join((REPO / rel).read_text(encoding="utf-8").split()), rel


def test_the_replay_surfaces_say_fidelity_is_not_independently_evaluated() -> None:
    """Until a measured k/N from an independent evaluation exists, say there is none."""
    for rel in ("README.md", "llms.txt", "docs/architecture/replay-modes.md", "docs/comparison.md"):
        text = " ".join((REPO / rel).read_text(encoding="utf-8").split())
        assert "fidelity has not been independently evaluated" in text, rel


def test_the_banned_patterns_match_the_phrasings_they_exist_to_catch() -> None:
    """Non-vacuity: each pattern catches the wording that actually shipped."""
    shipped = {
        "secret-redacted as a capsule property": "as portable, secret-redacted Run Capsules",
        "proof that no secret remains": "redaction-proof.json  <- proof no secrets leaked",
        "a stale replay-mode count": "and four replay modes (forensic, mocked, semantic, exact)",
        "default signing of capsules": "record runs as signed, replayable Run Capsules",
        "unscoped flight-simulator replay": "NovaFabric is a flight simulator - it re-flies the route.",
        "a redaction proof presented as intact evidence": "# schema-valid, redaction proof intact",
        "deterministic re-execution": "the pipeline re-executes deterministically, serving",
        "a secret-scan record presented as proof": (
            "redaction-proof.json  ← proof that secret scanning ran and what it removed"
        ),
        "MCP tool serving stated without its release": (
            "**Only MCP tool calls are substituted:** every other tool runs live"
        ),
        "an unscoped 'no live model call' replay claim": (
            "served from the capsule, so no live model call is made and the original model"
        ),
        "mocked replay promised without keys or network": (
            "A reviewer can then, without your API keys and without network access:"
        ),
        "unsupported calls said never to reach the network": (
            "an extra, unmatched or unsupported call fails the replay instead of reaching"
        ),
        "workload re-execution promised offline": (
            "nova replay re-runs it offline with no API keys"
        ),
        "core workflow promised offline": (
            "the core workflow (capture, validate, replay, diff, lineage)"
        ),
        "a stale count of five modes": "in one of **five honest, falsifiable",
        "replay said to need no network, ever": "require no network, ever. The features",
        "only intervention said to write a capsule": "only an `intervention` replay also writes a new",
        "a signature or anchor called non-repudiation": "finality, and non-repudiation binding (P1/P2)",
        "every model call said to be captured": "captures every LLM round-trip into",
        "server data said to be in Postgres": "server mode writes to your own Postgres.",
        "a scan record said to show that no secret leaked": (
            "or show that no secret leaked into the record"
        ),
    }
    assert set(shipped) == set(BANNED)
    for label, phrase in shipped.items():
        assert BANNED[label].search(phrase), f"{label!r} no longer matches {phrase!r}"
    for label, phrase in (
        ("workload re-execution promised offline", "capture, validate, replay, diff, and"),
        ("core workflow promised offline", "the core features work fully offline."),
        ("server data said to be in Postgres", "(SQLite by default, Postgres for row-level security"),
        ("server data said to be in Postgres", "budgets and keyset pages, on SQLite or Postgres."),
    ):
        assert BANNED[label].search(phrase), f"{label!r} no longer matches {phrase!r}"


def test_the_banned_patterns_leave_true_statements_alone() -> None:
    for legitimate in (
        'write "secret-scanned", not "secret-redacted"',
        "a signed Evidence Bundle that verifies offline",
        "the four single-capsule modes of",
        "It is not proof that no secret remains.",
        "Run Capsules can be sealed with the user's own key",
        "a model call on any other surface runs live, and the report may not count it",
        'the wording not to use is "no live model call"',
    ):
        for label, pattern in BANNED.items():
            assert not pattern.search(legitimate), f"{label!r} over-matched {legitimate!r}"


def test_readme_secret_rule_count_matches_the_rule_pack() -> None:
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    counts = re.findall(r"(\d+) API-key and token rules", readme)
    assert counts, "README no longer states the secret-scanner rule count"
    assert {int(c) for c in counts} == {len(secrets._RULES)}, (
        f"README says {counts} rules; {secrets.PACK_NAME} {secrets.PACK_VERSION} "
        f"has {len(secrets._RULES)}"
    )


def test_no_public_doc_states_a_stale_secret_rule_count() -> None:
    """The glossary said 27 rules and the comparison page 18 while the pack had 31: the
    README was the only page held to the code."""
    count = re.compile(r"\((\d+)\s+(?:API-key(?:/|\s+and\s+)token\s+)?rules\b", re.I)
    assert count.findall("(27 rules) (18 API-key/token rules; (31 API-key and token rules,") == [
        "27",
        "18",
        "31",
    ]
    documents = [REPO / "README.md", REPO / "llms.txt"] + [
        path for path in sorted((REPO / "docs").rglob("*.md")) if "releases" not in path.parts
    ]
    stated = {
        (path.relative_to(REPO).as_posix(), int(number))
        for path in documents
        for number in count.findall(path.read_text(encoding="utf-8"))
    }
    assert {rel for rel, _ in stated} >= {"README.md", "docs/glossary.md", "docs/comparison.md"}
    offenders = sorted(item for item in stated if item[1] != len(secrets._RULES))
    assert not offenders, f"the pack has {len(secrets._RULES)} rules: {offenders}"


def test_capsule_sealing_is_labelled_experimental_where_it_is_summarised() -> None:
    """NovaSeal is experimental in the glossary; the README table called it ``works today``."""
    glossary = (REPO / "docs/glossary.md").read_text(encoding="utf-8")
    assert re.search(r"^\| \*\*NovaSeal\*\*.*\| experimental \|", glossary, re.M)
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    row = re.search(r"^\| \*\*Signed evidence\*\*.*$", readme, re.M)
    assert row and "capsule seals experimental" in row.group(0)
    assert "Sealing is opt-in and experimental." in readme
    for rel in ("novaseal-configuration", "novaseal-key-management", "novaseal-stability"):
        page = (REPO / "docs" / f"{rel}.md").read_text(encoding="utf-8")
        assert "**Status:** Experimental" in page, rel


_NUMBER_WORDS = {2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven"}


def _replay_modes() -> tuple[str, ...]:
    return typing.get_args(typing.get_type_hints(ReplayFlags)["mode"])


def test_no_claim_surface_states_a_stale_secret_pattern_count() -> None:
    """A count of key patterns must be the rule pack's; ``docs/concepts.md`` said 12 long
    after the pack moved. When ``main`` grows the pack past the latest release, add that
    release's count here until the next tag (v0.104.0 shipped 14; v0.105.0 ships the
    current pack)."""
    from novafabric.capture.secrets import _RULES

    allowed = {len(_RULES)}
    count = re.compile(r"\b(\d+)\s+(?:LLM\s+)?(?:provider\s+)?key\s+patterns\b", re.I)
    offenders = [
        f"{rel}:{number}: {line.strip()[:120]}"
        for rel in CLAIM_SURFACES
        for number, line in enumerate(_lines(rel), 1)
        for match in count.finditer(line)
        if int(match.group(1)) not in allowed
    ]
    assert count.search("for 12 LLM provider key patterns")  # non-vacuity: the shipped phrasing
    assert not offenders, "\n".join(offenders)


#: ``--mode`` values that re-run the workload; the docs call the rest "capsule checks".
_REEXECUTING = {"mocked", "intervention"}


def _group_words() -> tuple[str, str]:
    modes = set(_replay_modes())
    assert _REEXECUTING <= modes
    return _NUMBER_WORDS[len(_REEXECUTING)], _NUMBER_WORDS[len(modes - _REEXECUTING)]


def test_readme_replay_mode_count_and_table_match_the_engine() -> None:
    replays, checks = _group_words()
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    assert f"**{replays} replay modes and {checks} capsule checks**" in readme
    for mode in _replay_modes():
        group = "Replay mode" if mode in _REEXECUTING else "Capsule check"
        assert re.search(rf"^\| `{mode}`[^|]*\| {group} \|", readme, re.M), (
            f"README replay table lacks `{mode}` as a {group.lower()}"
        )
    llms = (REPO / "llms.txt").read_text(encoding="utf-8")
    assert f"**Replay modes:** {replays}" in llms
    assert f"**Capsule checks:** {checks}" in llms


def test_citation_and_zenodo_name_every_replay_mode() -> None:
    replays, checks = _group_words()
    for rel in ("CITATION.cff", ".zenodo.json"):
        text = " ".join((REPO / rel).read_text(encoding="utf-8").split())
        assert f"{replays} replay modes" in text, f"{rel} lost its replay-mode count"
        assert f"{checks} capsule checks" in text, f"{rel} lost its capsule-check count"
        for mode in _replay_modes():
            assert mode in text, f"{rel} does not name replay mode {mode!r}"


def test_pypi_keywords_mirror_citation_cff() -> None:
    """pyproject.toml says its keywords mirror CITATION.cff; hold it to that."""
    project = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    citation = yaml.safe_load((REPO / "CITATION.cff").read_text(encoding="utf-8"))
    extra = set(project["keywords"]) - set(citation["keywords"])
    assert not extra, f"PyPI keywords not in CITATION.cff: {sorted(extra)}"


@pytest.mark.parametrize(
    "rel",
    [
        "examples/langchain-agent/README.md",
        "examples/langchain-agent/agent.py",
        "docs/tutorials/feature-tour.md",
    ],
)
def test_the_langchain_capture_text_states_the_openai_gap(rel: str) -> None:
    """``langchain-openai`` calls the SDK through ``with_raw_response``, recorded without a reply."""
    text = " ".join(" ".join(_lines(rel)).split())
    assert re.search(r"langchain-openai`?[^.]{0,80}reply is not recorded", text), rel
    assert not re.search(r"every LLM round-trip \(", text, re.I), rel


@pytest.mark.parametrize(
    "rel", ["examples/langchain-agent/README.md", "docs/tutorials/feature-tour.md"]
)
def test_the_langchain_text_does_not_offer_mocked_replay_for_either_provider(rel: str) -> None:
    """Both provider packages call ``with_raw_response``, which mocked replay refuses."""
    text = " ".join(" ".join(_lines(rel)).split())
    assert re.search(
        r"(Both|either)[^.]{0,60}package[^.]{0,120}`with_raw_response`[^.]{0,140}refuses to start",
        text,
    ), rel


#: Where the help and package text about regulations and the product category is written.
REGULATORY_SURFACES: tuple[str, ...] = (
    "src/novafabric/cli/aibom.py",
    "src/novafabric/cli/capture.py",
    "src/novafabric/cli/export_c2pa.py",
    "src/novafabric/cli/export_evidence.py",
    "src/novafabric/evidence/c2pa_exporter.py",
    "docs/cli-reference.md",
    "docs/README.md",
    "docs/user-guide.md",
    "deploy/helm/novafabric/Chart.yaml",
    "ui/dashboard/src/components/dashboard/commands/commandRegistry.ts",
    "ui/dashboard/src/components/dashboard/commands/generatedCommands.ts",
)

#: An export is an input to a legal duty, never the thing that meets it.
UNSUPPORTED_REGULATORY: dict[str, re.Pattern[str]] = {
    "an export said to satisfy or be required by the AI Act": re.compile(
        r"(?:satisfies|required\s+(?:by|for))\s+(?:the\s+)?EU\s+AI\s+Act", re.I
    ),
    "an AI BOM said to be required for CRA compliance": re.compile(
        r"required\s+(?:for|by\s+the)\s+EU\s+Cyber\s+Resilience|for\s+EU\s+CRA\s+compliance",
        re.I,
    ),
    "a superseded CRA deadline": re.compile(r"deadline\s+September\s+2026", re.I),
    "the old product category": re.compile(r"replayable\s+AI\s+infrastructure", re.I),
}


def _joined(text: str) -> str:
    """One line, with adjacent string literals merged, so a wrapped claim is still found."""
    return " ".join(re.sub(r'"\s*\n\s*"', "", text).split())


def test_help_and_package_text_make_no_unsupported_regulatory_claim() -> None:
    offenders = [
        f"{rel}: {label}"
        for rel in REGULATORY_SURFACES
        for label, pattern in UNSUPPORTED_REGULATORY.items()
        if pattern.search(_joined((REPO / rel).read_text(encoding="utf-8")))
    ]
    assert not offenders, "\n".join(offenders)


def test_the_regulatory_patterns_catch_what_shipped_and_allow_scoped_wording() -> None:
    shipped = {
        "an export said to satisfy or be required by the AI Act": 'Satisfies the "\n "EU AI Act',
        "an AI BOM said to be required for CRA compliance": (
            "Required for EU Cyber Resilience Act (CRA)\n    compliance"
        ),
        "a superseded CRA deadline": "compliance (deadline September 2026).",
        "the old product category": "NovaFabric — replayable AI infrastructure.",
    }
    assert set(shipped) == set(UNSUPPORTED_REGULATORY)
    for label, phrase in shipped.items():
        assert UNSUPPORTED_REGULATORY[label].search(_joined(phrase)), label
    scoped = "can support EU AI Act Art.50 work; reporting duties apply from 2026-09-11"
    for label, pattern in UNSUPPORTED_REGULATORY.items():
        assert not pattern.search(scoped), label

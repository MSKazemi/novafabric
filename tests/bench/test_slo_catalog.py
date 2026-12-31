"""SLO catalog guards (ADR-0248 slice 1).

The catalog is only a contract if a mechanism enforces its honesty rules:

- every entry is well-formed for its status;
- every ``gated`` entry names a gate that actually exists;
- every ``measured`` entry is within its revalidation window — a stale
  measurement fails here by id until re-measured or demoted to ``target``;
- the generated ``docs/slo.md`` matches the catalog byte-for-byte;
- the other documents that quote a measurement say what the catalog says.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from bench.slo import VALID_STATUSES, load_catalog

REPO = Path(__file__).resolve().parents[2]

_REQUIRED_ALWAYS = {"id", "title", "status", "value", "unit", "workload"}
_REQUIRED_BY_STATUS = {
    "gated": {"gate", "tier"},
    "measured": {"hardware", "measured_on", "revalidate_by", "source"},
    "target": set(),
}

#: Every document, besides the generated ``docs/slo.md``, that states the figure of a measured
#: entry: (document, entry id, the words that state it). Braces are filled from the entry.
_QUOTES = (
    (
        "docs/benchmarks.md",
        "capture.absolute-overhead.mean",
        "a VM with 8 virtual CPUs found a mean of {value} seconds",
    ),
    (
        "docs/ops/deployment-matrix.md",
        "capture.absolute-overhead.mean",
        "| {value} {unit} | 30 repetitions per point on one 8-vCPU cloud VM, {measured_on};",
    ),
    (
        "docs/cli-reference.md",
        "query.persistent-index.speedup",
        "(1601 ms → 357 ms) and {value}× at 2,000 ([SLO catalog](slo.md), "
        "`query.persistent-index.speedup`, one 8-vCPU VM, {measured_on})",
    ),
    (
        "docs/cli-reference.md",
        "lineage.bulk-copy.throughput",
        "on one 8-vCPU VM ({measured_on}) batches of 500 stored {value} {unit}",
    ),
    (
        "docs/novaseal-configuration.md",
        "seal.log-verify.1m-entries.sqlite",
        "took at most {value} {unit} on SQLite",
    ),
    (
        "docs/novaseal-configuration.md",
        "seal.log-verify.1m-entries.postgres",
        "and {value} {unit} on Postgres (`seal.log-verify.1m-entries.postgres`) "
        "for a v2 log of that size with tiny entries on one 8-vCPU VM on {measured_on}",
    ),
    (
        "docs/ops/dashboard-scale.md",
        "diff.engine.100k-calls",
        "100,000 calls took {value} {unit} with a peak of 785 MB (slowest of 3 runs, {measured_on};",
    ),
)


def _read_document(name: str) -> str:
    return (REPO / name).read_text(encoding="utf-8")


def _quote_disagreements(
    catalog: Mapping[str, Mapping[str, Any]],
    quotes: tuple[tuple[str, str, str], ...],
    read: Callable[[str], str],
) -> list[str]:
    found = []
    for document, eid, words in quotes:
        entry = catalog[eid]
        if entry["status"] != "measured":
            found.append(
                f"{document}: quotes {eid} as a measurement, but its status is {entry['status']!r}"
            )
            continue
        expected = words.format(**entry)
        if expected not in " ".join(read(document).split()):  # prose wraps across lines
            found.append(f"{document}: does not say {expected!r} ({eid})")
    return found


def test_every_entry_is_well_formed() -> None:
    catalog = load_catalog()
    assert catalog, "SLO catalog parsed empty"
    for eid, entry in catalog.items():
        assert entry["status"] in VALID_STATUSES, f"{eid}: bad status {entry['status']!r}"
        missing = (_REQUIRED_ALWAYS | _REQUIRED_BY_STATUS[entry["status"]]) - set(entry)
        assert not missing, f"{eid}: missing required fields {sorted(missing)}"


def test_every_gated_entry_names_a_real_gate() -> None:
    for eid, entry in load_catalog().items():
        if entry["status"] != "gated":
            continue
        path_str, sep, name = entry["gate"].partition("::")
        assert sep, f"{eid}: gate must be '<file>::<name>', got {entry['gate']!r}"
        gate_file = REPO / path_str
        assert gate_file.is_file(), f"{eid}: gate file {path_str} does not exist"
        assert name in gate_file.read_text(), (
            f"{eid}: gate file {path_str} does not mention {name!r} — "
            "the gate this entry claims does not exist"
        )


def test_measured_entries_are_within_their_revalidation_window() -> None:
    today = dt.date.today()
    stale = [
        f"{eid} (revalidate_by {entry['revalidate_by']})"
        for eid, entry in load_catalog().items()
        if entry["status"] == "measured" and entry["revalidate_by"] < today
    ]
    assert not stale, (
        "measured SLO entries past their revalidation date — re-measure and update "
        f"measured_on/revalidate_by, or demote to status='target': {stale}"
    )


#: A measurement is renewed or demoted within about six months (the catalog's rule).
MAX_MEASUREMENT_AGE_DAYS = 185


def test_a_revalidation_date_cannot_be_pushed_without_a_new_measurement() -> None:
    late = {
        eid: (entry["revalidate_by"] - entry["measured_on"]).days
        for eid, entry in load_catalog().items()
        if entry["status"] == "measured"
        and (entry["revalidate_by"] - entry["measured_on"]).days > MAX_MEASUREMENT_AGE_DAYS
    }
    assert not late, f"revalidate_by more than {MAX_MEASUREMENT_AGE_DAYS} days after: {late}"


def test_docs_slo_page_matches_catalog() -> None:
    spec = importlib.util.spec_from_file_location(
        "gen_slo_docs", REPO / "scripts" / "gen_slo_docs.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    page = REPO / "docs" / "slo.md"
    assert page.is_file(), "docs/slo.md missing — run: python scripts/gen_slo_docs.py"
    assert page.read_text() == mod.render(), (
        "docs/slo.md is stale — run: python scripts/gen_slo_docs.py"
    )


def test_measured_sources_do_not_point_outside_the_published_tree() -> None:
    """A ``source`` a public reader cannot follow is not a source.

    ``slo_catalog.toml`` and the ``docs/slo.md`` generated from it are both
    published. Their ``source`` fields were citing raw campaign artifacts under
    ``experiments/`` and design rationale under ``design/adr/`` -- neither of
    which exists in the published tree, so every reference resolved to nothing
    for the only audience that reads a published catalog.

    The rule is not "the path exists": it exists in the development tree, which
    is exactly why the problem survived. The rule is that a repo-relative path
    in a ``source`` must be **tracked by the publishing git**, and anything that
    is not published must say so in words instead of pretending to be a link.
    """
    import subprocess

    private_prefixes = ("experiments/", "design/", ".claude/", "papers/", "1private/")
    offenders = []
    for eid, entry in load_catalog().items():
        source = str(entry.get("source", ""))
        for token in source.replace(",", " ").replace(";", " ").split():
            if not token.startswith(private_prefixes):
                continue
            offenders.append(f"{eid}: source cites unpublished path {token!r}")
    assert not offenders, (
        "SLO catalog sources point outside the published tree — name the artifact "
        "and mark it '(private research record)' / '(private design record)' "
        f"instead of citing a path readers cannot open: {offenders}"
    )

    # Anything that *does* look like a repo path must really be published.
    try:
        tracked = set(
            subprocess.run(
                ["git", "ls-files"], cwd=REPO, capture_output=True, text=True, check=True
            ).stdout.split()
        )
    except (OSError, subprocess.CalledProcessError):  # pragma: no cover - no git
        return
    if not tracked:  # pragma: no cover - not a checkout
        return
    dangling = []
    for eid, entry in load_catalog().items():
        for token in str(entry.get("source", "")).replace(",", " ").split():
            token = token.strip("();")
            if "/" not in token or not Path(token).suffix:
                continue
            if token not in tracked:
                dangling.append(f"{eid}: source cites {token!r}, untracked by the publishing git")
    assert not dangling, (
        "SLO catalog sources name repo paths the publishing git does not carry: "
        f"{dangling}"
    )


def test_documents_quoting_a_measurement_agree_with_the_catalog() -> None:
    disagreements = _quote_disagreements(load_catalog(), _QUOTES, _read_document)
    assert not disagreements, (
        "documents disagree with tests/bench/slo_catalog.toml — update the text (and its row "
        f"in _QUOTES): {disagreements}"
    )


def test_every_document_naming_a_measured_entry_is_checked() -> None:
    """A figure stated without its entry id is only checked when it is listed in ``_QUOTES``."""
    listed = {(document, eid) for document, eid, _words in _QUOTES}
    measured = [eid for eid, entry in load_catalog().items() if entry["status"] == "measured"]
    documents = [REPO / "README.md", *sorted((REPO / "docs").rglob("*.md"))]
    unlisted = [
        (name, eid)
        for path in documents
        if (name := path.relative_to(REPO).as_posix()) != "docs/slo.md"
        and not name.startswith("docs/releases/")
        for eid in measured
        if eid in _read_document(name) and (name, eid) not in listed
    ]
    assert not unlisted, f"add a row to _QUOTES for: {unlisted}"


def test_the_quote_check_reports_a_document_that_disagrees() -> None:
    quotes = (("page.md", "x", "a mean of {value} seconds"),)
    page = {"page.md": "it found a mean of\n4.56 seconds"}.__getitem__
    same = {"x": {"status": "measured", "value": 4.56}}
    remeasured = {"x": {"status": "measured", "value": 4.2}}
    demoted = {"x": {"status": "target", "value": 4.56}}

    assert _quote_disagreements(same, quotes, page) == []
    assert _quote_disagreements(remeasured, quotes, page) == [
        "page.md: does not say 'a mean of 4.2 seconds' (x)"
    ]
    assert _quote_disagreements(demoted, quotes, page) == [
        "page.md: quotes x as a measurement, but its status is 'target'"
    ]

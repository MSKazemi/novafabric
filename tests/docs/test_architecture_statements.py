"""Statements on the architecture pages that the code can decide, checked against it.

``test_architecture_diagrams.py`` compares the generated outputs with their
generator. That does not say the generator's words are true: the explainer said
that PEM keys, JWTs and passwords are not matched after rules for all three had
shipped, it listed twelve adapters while more had landed, and it named a release
that was never published. Each check here derives the expected answer from the
code (or the CHANGELOG) and is shown to fail on the old wording.

Only statements a test can derive belong here; prose about behaviour does not.
"""

from __future__ import annotations

import importlib.util
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, get_args

from novafabric._capsule_incomplete import RECOVERED_NAME
from novafabric.capture import secrets
from novafabric.capture.hooks._wire_body import GENERIC_WIRE_SURFACE
from novafabric.capture.streams import CAPSULE_STREAMS
from novafabric.cli import verify as cli_verify
from novafabric.diff._report import DiffReport
from novafabric.diff._withheld import ADAPTER_STREAMS
from novafabric.otel import logs_ingest
from novafabric.replay import _contract
from novafabric.serve import (
    body_limits,
    browser_session,
    inflight_bodies,
    link_files,
    send_deadline,
    stream_auth,
    tenancy,
)
from novafabric.serve.routers import topology_credential
from novafabric.server.resource_schemas import ScheduleReplayRequest
from novafabric.trust.novaseal.capsule_verify import tsa_chain_check

REPO = Path(__file__).resolve().parents[2]
ARCH = REPO / "docs" / "architecture"


def _read(name: str) -> str:
    """A page with its line wrapping removed."""
    return " ".join((ARCH / name).read_text(encoding="utf-8").split())


# -- secret detection --------------------------------------------------------

# Built from pieces, so that no scanner reads this file as holding a key.
_TOKEN = "Zq7" + "Xw9Lm2Rt5Vb8Nc4Hd6Kf1Ps3Gy0Ja"
#: What the explainer says is matched: phrase -> (a sample, the secret inside it).
_MATCHED = {
    "PEM private keys": (
        "-----BEGIN " + "PRIVATE KEY-----\n" + _TOKEN + "\n-----END " + "PRIVATE KEY-----",
        _TOKEN,
    ),
    "JWTs": (
        "eyJ" + "hbGciOiJIUzI1NiJ9." + "eyJ" + "zdWIiOiIxMjM0NTY3ODkwIn0." + _TOKEN,
        _TOKEN,
    ),
    "passwords in URLs": ("postgres://app:" + _TOKEN + "@db.internal:5432/x", _TOKEN),
    "values named like secrets": ("client_secret=" + _TOKEN, _TOKEN),
    "known key formats": ("sk-" + "ant-api03-" + _TOKEN * 3, _TOKEN),
}


def _redacted(text: str) -> str:
    """*text* as a capsule's captured output holds it after the secret scan."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "outputs" / "stdout.txt"
        out.parent.mkdir()
        out.write_text(text, encoding="utf-8")
        secrets.SecretScannerV0(Path(tmp), "01J" + "0" * 23).scan_and_redact()
        return out.read_text(encoding="utf-8")


def _denied_matches(html: str) -> list[str]:
    """Clauses that call something the scanner matches "not matched" or "not found"."""
    plain = re.sub(r"<[^>]+>|\"\s*\"", "", html)
    return [
        clause.strip()
        for clause in re.split(r"[.;]|, but ", plain)
        if re.search(r"\bnot (?:matched|found)\b", clause)
        and re.search(r"\bPEM\b|\bJWTs?\b|\b[Pp]asswords?\b", clause)
    ]


def test_the_explainer_names_only_secrets_the_scanner_matches() -> None:
    html = (ARCH / "explainer.html").read_text(encoding="utf-8")
    for phrase, (sample, secret) in _MATCHED.items():
        assert phrase in html, f"the explainer no longer says {phrase!r}: update this table"
        assert secret not in _redacted(sample), f"the explainer says {phrase} are matched"
    assert not _denied_matches(html)


# -- framework adapters ------------------------------------------------------

#: Adapter module -> the name the explainer gives it, in the "N adapters ship" list.
_FRAMEWORKS = {
    "a2a": "A2A",
    "autogen": "AutoGen",
    "bedrock_agentcore": "Bedrock AgentCore",
    "crewai": "CrewAI",
    "dspy": "DSPy",
    "google_adk": "Google ADK",
    "haystack": "Haystack",
    "langgraph": "LangGraph",
    "llamaindex": "LlamaIndex",
    "openai_agents": "OpenAI Agents",
    "pydantic_ai": "Pydantic AI",
    "smolagents": "smolagents",
}
#: Named in their own sentence.
_DECORATORS = {"ray_core": "Ray Core", "ray_serve": "Ray Serve", "ray_train": "Ray Train"}
#: Modules that capture no agent framework of their own.
_NOT_FRAMEWORKS = {"git", "langchain_tools", "langfuse", "mlflow"}
_NUMBERS = dict(
    enumerate("Ten Eleven Twelve Thirteen Fourteen Fifteen Sixteen Seventeen".split(), 10)
)


def _adapter_modules() -> set[str]:
    folder = REPO / "src" / "novafabric" / "adapters"
    return {p.stem for p in folder.glob("*.py") if not p.stem.startswith("_")}


def _adapter_errors(detail: str, node_lines: tuple[str, ...], modules: set[str]) -> list[str]:
    known = set(_FRAMEWORKS) | set(_DECORATORS) | _NOT_FRAMEWORKS
    errors = [f"adapters/{m}.py is not classified here" for m in sorted(modules - known)]
    errors += [f"adapters/{m}.py is gone" for m in sorted(known - modules)]
    for name in (*_FRAMEWORKS.values(), *_DECORATORS.values()):
        # "Ray Core tasks, Ray Train workers and Ray Serve requests" names all three.
        if name not in detail:
            errors.append(f"the explainer does not name {name}")
    count = _NUMBERS[len(_FRAMEWORKS)]
    if f"{count} framework adapters ship" not in detail:
        errors.append(f"the explainer should say {count} framework adapters ship")
    listed = " · ".join(node_lines[:3])
    more = re.search(r"\+(\d+) more", listed)
    named = [part for part in listed.split(" · ") if not part.startswith("+")]
    total = len(named) + (int(more.group(1)) if more else 0)
    if total != len(_FRAMEWORKS):
        errors.append(f"the adapter box adds up to {total}, not {len(_FRAMEWORKS)}")
    return errors


def _generator() -> Any:
    script = REPO / "scripts" / "gen_architecture_flows.py"
    spec = importlib.util.spec_from_file_location("gen_architecture_flows", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["gen_architecture_flows"] = module
    spec.loader.exec_module(module)
    return module


def test_the_explainer_lists_every_framework_adapter() -> None:
    story = _generator().STORY
    detail = next(s.detail for s in story.steps if "framework adapters ship" in s.detail)
    lines = next(n.lines for n in story.nodes if n.id == "adapt")
    assert not _adapter_errors(detail, lines, _adapter_modules())


# -- releases ----------------------------------------------------------------


def _unpublished(changelog: str) -> set[str]:
    """Versions whose own CHANGELOG section says they were never published."""
    return set(
        re.findall(
            r"^## \[(\d+\.\d+\.\d+)\].*\n\s*\*\*(?:Not tagged or published|Tagged but never "
            r"published)",
            changelog,
            re.M,
        )
    )


def _claims_a_release(text: str, versions: set[str]) -> list[str]:
    """ "after v1.2.3" and the like, for a version nobody can install."""
    return [
        match.group(0)
        for version in sorted(versions)
        for match in re.finditer(
            rf"\b(?:after|since|new in|released in) v?{re.escape(version)}\b", text
        )
    ]


def test_no_architecture_page_names_an_unpublished_release_as_released() -> None:
    changelog = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    unpublished = _unpublished(changelog)
    pages = [*ARCH.glob("*.md"), ARCH / "explainer.html"]
    pages += (REPO / "docs" / "assets" / "architecture").glob("*.svg")
    found = {
        page.name: claims
        for page in pages
        if (claims := _claims_a_release(page.read_text(encoding="utf-8"), unpublished))
    }
    assert not found


# -- what mocked replay serves -------------------------------------------------

#: Tool surface -> the name the statements give it.
_TOOL_SEAMS = {
    _contract.TOOL_SURFACE_MCP: "MCP",
    _contract.TOOL_SURFACE_PYTHON: "record.tool",
    _contract.TOOL_SURFACE_ADK: "ADK",
    _contract.TOOL_SURFACE_OPENAI_AGENTS: "Agents",
    _contract.TOOL_SURFACE_LANGCHAIN: "LangChain",
    _contract.TOOL_SURFACE_PYDANTIC_AI: "Pydantic AI",
}


def _model_surface_name(queue: str) -> str:
    """The name a statement must use for the replay queue *queue*."""
    if queue.startswith("ollama"):
        return "Ollama"
    if queue.startswith("aws.bedrock"):
        return "Bedrock"
    names = {"openai": "Chat Completions", "openai.responses": "Responses"}
    names |= {"anthropic": "Messages", GENERIC_WIRE_SURFACE: "HTTP"}
    return names[queue]


def _unnamed(statement: str, names: set[str]) -> list[str]:
    return sorted(name for name in names if name not in statement)


def _step(flow: Any, ref: str) -> str:
    """Caption and detail of the one step of *flow* whose code reference holds *ref*."""
    (step,) = [s for s in flow.steps if ref in s.ref]
    return f"{step.caption} {step.detail}"


def _node(flow: Any, node_id: str) -> str:
    return " ".join(next(n.lines for n in flow.nodes if n.id == node_id))


def _walkthrough(title: str) -> str:
    """The body of one hand-written walkthrough step of the explainer."""
    html = (ARCH / "explainer.html").read_text(encoding="utf-8")
    match = re.search(rf'title: "{re.escape(title)}".*?body: "(.*?)",\n\s*ref:', html, re.S)
    assert match, f"no walkthrough step {title!r}"
    return match.group(1)


def test_the_replay_statements_name_every_served_tool_seam() -> None:
    assert set(_TOOL_SEAMS) == set(_contract.TOOL_SURFACES), "a tool surface is not named here"
    generator = _generator()
    statements = {
        "replay flow box": _node(generator.REPLAY, "tool"),
        "replay flow step": _step(generator.REPLAY, "MockToolDispatcher"),
        "story step": _step(generator.STORY, "_dispatcher.py:MockModelDispatcher · replay/_c"),
        "walkthrough": _walkthrough("Replay in mocked mode"),
    }
    # The box abbreviates "OpenAI Agents" to "Agents", which every name here allows.
    missing = {k: _unnamed(v, set(_TOOL_SEAMS.values())) for k, v in statements.items()}
    assert not {k: v for k, v in missing.items() if v}


def test_the_replay_flow_names_every_served_model_surface() -> None:
    names = {_model_surface_name(queue) for queue in _contract.MODEL_SURFACES}
    assert not _unnamed(_node(_generator().REPLAY, "model"), names)


# -- what nova diff compares ----------------------------------------------------

#: Report section -> the word the statements use for it.
_SECTIONS = {
    "environment": "nvironment",
    "model_calls": "model",
    "tool_calls": "tool",
    "outputs": "outputs/",
    "assets": "assets",
}


def _report_sections() -> set[str]:
    one = [{"changed": True}]
    report = DiffReport(
        run_a_id="a",
        run_b_id="b",
        env_changes=one,
        model_call_pairs=one,
        tool_call_pairs=one,
        output_changes=one,
        asset_changes=one,
    )
    return {row["section"] for row in report.differing_sections}


def test_the_diff_statements_name_every_report_section() -> None:
    assert _report_sections() == set(_SECTIONS), "a report section is not named here"
    generator = _generator()
    for statement in (
        _step(generator.DIFF, "DiffEngine.compare"),
        _step(generator.STORY, "DiffEngine.compare"),
    ):
        assert not _unnamed(statement, set(_SECTIONS.values()))


def test_the_diff_gate_statement_names_an_unfinished_capture() -> None:
    report = DiffReport(run_a_id="a", run_b_id="b", incomplete_captures=["a"])
    assert not report.is_complete  # nothing differs, and the gate still cannot pass it
    assert "unfinished capture" in _step(_generator().DIFF, "DiffReport.is_complete")


# -- what nova verify leaves unchecked ------------------------------------------


def test_the_verify_statements_give_the_conditions_the_code_gives() -> None:
    with cli_verify.console.capture() as captured:
        cli_verify._print_log_inclusion("not-checked", [])
    printed = " ".join(captured.get().split())
    assert "NOT CHECKED" in printed and "carries no inclusion proof" in printed
    assert not tsa_chain_check(None, b"", []).ok  # a missing token, with anchors asked for
    for statement in (
        _step(_generator().STORY, "cli/verify.py:verify_cmd"),
        _walkthrough("Verify the seal"),
    ):
        assert "no carried proof" in statement  # not "no log is configured"
        assert "unless TSA CA certificates" in statement


# -- names and numbers the pages copy from the code ---------------------------


def _stream_gaps(page: str) -> list[str]:
    """Capsule stream files with no row in the page's file tables."""
    rows = "\n".join(line for line in page.splitlines() if line.startswith("|"))
    names = CAPSULE_STREAMS | set(ADAPTER_STREAMS) | {RECOVERED_NAME}
    return sorted(name for name in names if f"`{name}`" not in rows)


def test_the_capsule_page_has_a_row_for_every_stream() -> None:
    assert not _stream_gaps((ARCH / "run-capsule.md").read_text(encoding="utf-8"))


def test_the_tenancy_table_matches_the_registry() -> None:
    page = (ARCH / "serve-request-path.md").read_text(encoding="utf-8")
    for kind in tenancy.TenancyClass:
        row = re.search(rf"^\| `{kind.value}`[^|]*\|(.*)\|$", page, re.M)
        assert row, f"no table row for {kind.value}"
        in_code = {n for n, s in tenancy.STORE_TENANCY.items() if s.tenancy is kind}
        assert set(re.findall(r"`(\w+)`", row.group(1))) == in_code, kind.value


def _values() -> list[tuple[str, str, tuple[str, ...]]]:
    """(page, the statement with its values as groups, what the code says)."""

    def n(value: float) -> str:
        return f"{value:g}"

    serve, server = "serve-request-path.md", "server-data-plane.md"
    mib = 1024 * 1024
    otlp_413 = str(body_limits.BodyTooLargeError(0).status_code)
    return [
        (
            "explainer.html",
            r"a body over (\d+) MiB is a (\d{3}), more than ([\d,]+) records",
            (
                n(logs_ingest.MAX_REQUEST_BYTES / mib),
                otlp_413,
                f"{logs_ingest.MAX_RECORDS_PER_REQUEST:,}",
            ),
        ),
        (serve, r"single-use ticket \((\d+) minutes\)", (n(link_files.LINK_TICKET_TTL_S / 60),)),
        (
            serve,
            r"ends after (\d+) minutes without a request, after (\d+) hours",
            (
                n(browser_session.SESSION_IDLE_TTL_S / 60),
                n(browser_session.SESSION_TTL_S / 3600),
            ),
        ),
        (serve, r"for one stream \((\d+) seconds\)", (n(stream_auth.STREAM_TICKET_TTL_S),)),
        (
            serve,
            r"token that lives (\d+) minutes",
            (n(topology_credential.TOPOLOGY_CREDENTIAL_TTL_S / 60),),
        ),
        (
            serve,
            r"`NOVA_SERVE_MAX_BODY_BYTES` \((\d+) MiB\)",
            (n(body_limits._DEFAULT_MAX_BODY_BYTES / mib),),
        ),
        (
            serve,
            r"\((\d+) MiB on a shared server",
            (n(inflight_bodies.DEFAULT_MAX_INFLIGHT_BODY_BYTES / mib),),
        ),
        (
            serve,
            r"`NOVA_SERVE_SEND_TIMEOUT_S` seconds \((\d+),",
            (n(send_deadline.DEFAULT_SEND_TIMEOUT_S),),
        ),
        (
            server,
            r"default (\d+), at most (\d+)",
            (n(stream_auth.DEFAULT_RECHECK_S), n(stream_auth.MAX_RECHECK_S)),
        ),
        (
            server,
            r"takes the modes `(\w+)`, `(\w+)` and `(\w+)`",
            get_args(ScheduleReplayRequest.model_fields["mode"].annotation),
        ),
        ("pipeline.md", r"`gitleaks-core-v0`, pack ([\d.]+)\)", (secrets.PACK_VERSION,)),
    ]


def _value_errors(page: str, pattern: str, expected: tuple[str, ...]) -> list[str]:
    match = re.search(pattern, page)
    if not match:
        return [f"statement not found: {pattern} (update the page or this table)"]
    if sorted(match.groups()) != sorted(expected):
        return [f"page says {match.groups()}, code says {expected}: {pattern}"]
    return []


def test_the_numbers_on_the_pages_match_the_code() -> None:
    errors = [
        f"{name}: {error}"
        for name, pattern, expected in _values()
        for error in _value_errors(_read(name), pattern, expected)
    ]
    assert not errors


# -- the checks fail on what was wrong ----------------------------------------


def test_the_checks_catch_the_wording_they_exist_for() -> None:
    assert _denied_matches(
        'Detection is rule-based: PEM " "keys, JWTs and passwords, for example, are '
        "<strong>not</strong> matched."
    )
    assert _denied_matches("a secret in a format no rule matches (a PEM key) is not found.")
    assert not _denied_matches("JWTs are matched, but a secret no rule describes is not found.")

    old_detail = "Twelve framework adapters ship: " + ", ".join(_FRAMEWORKS.values())
    errors = _adapter_errors(
        old_detail,
        ("LangGraph · CrewAI", "ADK · AutoGen · DSPy", "LlamaIndex · +5 more"),
        _adapter_modules() | {"new_framework"},
    )
    assert "adapters/new_framework.py is not classified here" in errors
    assert "the explainer does not name Ray Core" in errors
    assert "the adapter box adds up to 11, not 12" in errors

    changelog = "## [9.9.9] - 2099-01-01\n\n**Not tagged or published.** Ships later.\n"
    assert _unpublished(changelog) == {"9.9.9"}
    assert _claims_a_release("on main, unreleased (after v9.9.9)", {"9.9.9"})

    assert _unnamed("MCP · record.tool ADK · Agents · LangChain", set(_TOOL_SEAMS.values())) == [
        "Pydantic AI"
    ]
    assert _unnamed("Environment, model calls, tool calls and outputs/", set(_SECTIONS.values()))
    assert _value_errors(
        "over 16 MiB or 10,000 records is a 400",
        r"a body over (\d+) MiB is a (\d{3})",
        ("16", "413"),
    )

    assert "recovered.json" in _stream_gaps("| `model-calls.jsonl` | calls |\n`recovered.json`")
    assert _value_errors("ticket (5 minutes)", r"ticket \((\d+) minutes\)", ("10",))

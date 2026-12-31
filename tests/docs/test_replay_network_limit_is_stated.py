"""A surface that reports what a mocked replay saw on the network says what it cannot see.

Only ``socket.socket.connect`` / ``connect_ex`` attempts on IPv4/IPv6 are counted, in
the replayed Python process and the Python children that report in. A connection native
code opens itself (``grpcio``, ``uvloop`` TCP), a Unix socket, UDP sent without
``connect``, direct ``_socket`` use and a DNS lookup are not counted, and a command that
is not Python is not observed. So a zero count never shows that nothing reached the
network, and no surface may read as if it did.

Each assertion is made on what a reader sees: the rendered help and result lines, the
divergence message, the dashboard source, the documentation pages, the schema
descriptions and the chunk the shipped dashboard page actually loads.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.cli.replay import _print_network
from novafabric.replay import _unserved_network

_ROOT = Path(__file__).resolve().parents[2]
_STATIC = _ROOT / "src/novafabric/serve/static"
_ANSI = re.compile(r"\x1b\[[0-9;]*m")

runner = CliRunner()


def _flat(text: str) -> str:
    """*text* as a reader sees it: no colour codes, help-panel borders or wrapping."""
    return " ".join(_ANSI.sub("", text).replace("│", " ").split())


# ── nova replay --help ───────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def replay_help() -> str:
    result = runner.invoke(app, ["replay", "--help"], env={"COLUMNS": "200"})
    assert result.exit_code == 0, result.output
    return _flat(result.output)


@pytest.mark.parametrize(
    "phrase",
    [
        "IPv4/IPv6 connect() calls on Python sockets",
        "Not counted: connections native code opens itself (grpcio, uvloop TCP), Unix "
        "sockets (named as a gap, coverage partial) and DNS lookups",
        "datagrams sent with sendto/sendmsg (also on a direct _socket",
        "A command that is not Python is not observed itself",
        "A zero count never shows that nothing reached the network",
    ],
)
def test_the_help_says_what_is_counted(replay_help: str, phrase: str) -> None:
    assert phrase in replay_help


def test_the_help_qualifies_no_live_call(replay_help: str) -> None:
    # Once for --require-faithful, once for the verdict in the command help.
    assert replay_help.count("no live call that replay can observe") >= 2
    assert not re.search(r"no live call(?! that replay can observe)", replay_help)


# ── the result lines ─────────────────────────────────────────────────────────


def _network_lines(capsys: pytest.CaptureFixture[str], contract: dict[str, Any]) -> str:
    _print_network(contract)
    return _flat(capsys.readouterr().out)


def test_a_zero_count_names_what_is_not_counted(capsys: pytest.CaptureFixture[str]) -> None:
    line = _network_lines(capsys, {"network_observed": True, "network_connections_live": 0})
    assert "network: 0 connect attempts from the replayed Python process" in line
    for phrase in (
        "counted: IPv4/IPv6 connect() on Python sockets and datagrams sent with sendto/sendmsg",
        "not native code (grpcio, uvloop, a database driver)",
        "Unix sockets",
        "DNS lookups",
    ):
        assert phrase in line


def test_an_unobserved_network_is_said_not_left_blank(
    capsys: pytest.CaptureFixture[str],
) -> None:
    line = _network_lines(capsys, {"network_observed": False, "network_connections_live": 0})
    assert "network: not observed" in line
    assert "this is not a count of zero" in line
    assert "0 connect" not in line


def test_a_contract_without_the_field_prints_no_network_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _network_lines(capsys, {}) == ""


def test_an_observed_child_reported_only_its_python_socket_calls(
    capsys: pytest.CaptureFixture[str],
) -> None:
    lines = _network_lines(capsys, {
        "network_observed": True, "network_connections_live": 1,
        "child_processes_spawned": 2, "child_processes_network_observed": 2,
        "child_processes_unobserved": 0, "child_processes_argv0": ["python"],
    })
    assert "all reported in (their Python-socket connect() calls are counted above)" in lines
    assert "all reported their connections" not in lines


def _capsule(tmp_path: Path, **manifest: Any) -> Path:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(
        {"run_id": "R1", "capture_mode": "cli-wrapper", "exit_code": 0, **manifest}
    ))
    return capsule


def test_replaying_a_command_that_is_not_python_says_the_network_was_not_observed(
    tmp_path: Path,
) -> None:
    capsule = _capsule(tmp_path, command=["sh", "-c", "exit 0"])
    ran = runner.invoke(app, ["replay", str(capsule), "-o", str(tmp_path / "out")])
    assert ran.exit_code == 0, ran.output
    assert "network: not observed" in _flat(ran.output)

    dry = runner.invoke(
        app, ["replay", str(capsule), "-o", str(tmp_path / "out"), "--dry-run"]
    )
    assert "network:" not in _flat(dry.output)


def test_a_refused_replay_prints_no_network_line(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, capture_mode="sdk-decorator")
    refused = runner.invoke(app, ["replay", str(capsule), "-o", str(tmp_path / "out")])
    assert refused.exit_code == 1, refused.output
    assert "network:" not in _flat(refused.output)


# ── the strict-mode divergence ───────────────────────────────────────────────


def test_the_divergence_message_does_not_claim_grpc_is_caught() -> None:
    divergence = _unserved_network.unserved_network_divergence(
        divergence_policy="fail", connections=1, connections_children=0,
        destinations=["192.0.2.1:443"], lower_bound=False,
    )
    assert divergence is not None
    message = divergence["message"]
    assert "an unregistered model provider or a raw-HTTP tool" in message
    assert "Only connect() calls on Python sockets are seen" in message
    assert "grpcio and other native-code connections raise no divergence" in message
    assert ", gRPC," not in message


def test_the_module_does_not_claim_unix_sockets_are_counted() -> None:
    doc = _flat(_unserved_network.__doc__ or "")
    assert "AF_UNIX sockets are not counted as connections" in doc
    assert "and AF_UNIX sockets stay allowed: counted" not in doc
    assert "a gRPC transport, a new provider" not in doc


# ── the dashboard, as source and as shipped ──────────────────────────────────

_DASHBOARD = {
    "ui/dashboard/src/components/replay/provenance.ts": (
        "connect() attempts on Python sockets, observed not blocked",
        "It does not show that nothing reached the network",
    ),
    "ui/dashboard/src/components/replay/modes.ts": (
        "connect() calls made through the Python socket module",
        "a zero count does not show that nothing reached the network",
        "An intervention result records no network count",
    ),
    "ui/dashboard/src/components/replay/ReplayViewer.tsx": (
        "No live model call that replay can observe",
        "a zero count does not show that nothing reached the network",
    ),
}


@pytest.mark.parametrize(
    ("surface", "phrase"),
    [(surface, phrase) for surface, phrases in _DASHBOARD.items() for phrase in phrases],
)
def test_the_dashboard_source_states_the_limit(surface: str, phrase: str) -> None:
    assert phrase in _flat((_ROOT / surface).read_text(encoding="utf-8"))


def _loaded_chunks() -> dict[str, str]:
    """Every script the dashboard page can load, from its references outwards."""
    page = (_STATIC / "dashboard/index.html").read_text(encoding="utf-8")
    pending = re.findall(r"/_astro/([A-Za-z0-9_.-]+\.js)", page)
    assert pending, "the dashboard page references no script"
    chunks: dict[str, str] = {}
    while pending:
        name = pending.pop()
        if name in chunks:
            continue
        path = _STATIC / "_astro" / name
        assert path.is_file(), f"a loaded chunk is missing: {name}"
        chunks[name] = path.read_text(encoding="utf-8")
        pending += re.findall(r"""["'`](?:\./|_astro/)([A-Za-z0-9_.-]+\.js)["'`]""",
                              chunks[name])
    return chunks


# Rendered only by the public demo page, which the wheel does not ship.
_DEMO_ONLY = "ui/dashboard/src/components/replay/ReplayViewer.tsx"


def test_the_chunks_the_page_loads_carry_the_same_text() -> None:
    shipped = " ".join(_loaded_chunks().values())
    for surface, phrases in _DASHBOARD.items():
        if surface == _DEMO_ONLY:
            continue
        for phrase in phrases:
            assert phrase in shipped, (
                f"{surface}: rebuild the bundle (npm run build:dashboard): {phrase}"
            )


# ── documentation pages ──────────────────────────────────────────────────────

# page -> (what it must say, what it must no longer say)
_PAGES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "docs/architecture/replay-modes.md": (
        (
            "Unix sockets (AF_UNIX) and DNS lookups. Also counted",
            "A zero count never shows that nothing reached the network",
            "process coverage, not connection coverage",
            "child_processes_unobserved whenever the replay contract carries them",
            "elsewhere a compiled module it does not know does the same",
            "On other systems what a loaded library imports cannot be read",
        ),
        (
            "elsewhere the coverage is always partial",
            "elsewhere, native code it does not know leaves no trace",
            "can still connect while the coverage reads complete",
            "Loopback and AF_UNIX sockets are never unserved",
            "with zero live model calls",
            "live_calls counts child_processes_spawned",
            "child_processes_spawned whenever the replay contract carries them",
        ),
    ),
    "docs/cli-reference.md": (
        (
            "no live call that replay can observe",
            "network: not observed",
            "counted: IPv4/IPv6 connect() on Python sockets and datagrams sent with sendto/sendmsg",
            "Unix sockets (named in network_observation_gaps",
        ),
        (
            "mocked semantics (zero-token)",
            "zero-token intervention replays",
            "0 live connections from the replayed Python process",
        ),
    ),
    "docs/comparison.md": (
        ("on other systems what a library imports cannot be read",),
        ("can still leave it faithful, as can a DNS lookup", "so no replay reads faithful"),
    ),
    "docs/glossary.md": (("no live call that replay can observe",), ()),
    "docs/concepts.md": (
        ("records no network count", "IPv4/IPv6"),
        ("zero live tokens", "zero-token replay", "records neither a live-call count"),
    ),
    "docs/architecture/explainer.html": (
        ("a model call that replay does not intercept still runs live",),
        ("the LLM spends no tokens",),
    ),
    "docs/tutorials/novafabric-vs-langfuse.md": (
        ("a model call that replay does not intercept still runs live",),
        ("so no model call is made",),
    ),
    "docs/user-guide.md": (("Unix sockets", "DNS lookups"), ("no replay reads faithful",)),
    "docs/faq.md": (("no live call that replay can observe",), ()),
    "docs/dashboard.md": (("the two network counters are left out",), ()),
}


def _page(path: str) -> str:
    return _flat((_ROOT / path).read_text(encoding="utf-8").replace("`", ""))


@pytest.mark.parametrize(("path", "rules"), _PAGES.items())
def test_the_page_states_the_limit(
    path: str, rules: tuple[tuple[str, ...], tuple[str, ...]]
) -> None:
    text = _page(path)
    present, absent = rules
    assert [p for p in present if p not in text] == [], f"{path} does not say"
    assert [p for p in absent if p in text] == [], f"{path} still says"


# ── schema descriptions ──────────────────────────────────────────────────────

_SCHEMA_DIRS = ("schemas", "src/novafabric/schemas", "ui/dashboard/src/data/schemas")


def _contract_descriptions(directory: str) -> dict[str, str]:
    schema = json.loads((_ROOT / directory / "replay-result.schema.json").read_text())
    properties = schema["properties"]["replay_contract"]["properties"]
    return {
        name: properties[name]["description"]
        for name in ("network_observed", "network_connections_live",
                     "network_observation_scope", "network_observation_coverage")
    }


@pytest.mark.parametrize("directory", _SCHEMA_DIRS)
def test_the_schema_says_complete_is_about_processes(directory: str) -> None:
    text = _contract_descriptions(directory)
    assert "Process coverage, not connection coverage" in text["network_observation_coverage"]
    assert "DNS lookups" in text["network_connections_live"]
    assert "not that nothing was contacted" in text["network_observed"]
    assert "socket.socket connect" in text["network_observation_scope"]


def test_the_schema_copies_describe_the_counters_alike() -> None:
    first, *others = [_contract_descriptions(d) for d in _SCHEMA_DIRS]
    assert all(other == first for other in others)

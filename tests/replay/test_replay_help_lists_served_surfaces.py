"""``nova replay --help`` lists the model surfaces mocked replay serves, from the table.

The help used to be a hand-written docstring that still named Ollama and Hugging Face
as surfaces mocked replay cannot serve after ADR-0320 (Ollama) and ADR-0324 (generic
wire) made them servable. The served list is now rendered from
``novafabric.replay._servability.SERVED_SURFACES``. These tests derive every phrase
the help names as served from the table's own examples and check, for each one, that
the help shows it, that its row serves a record of that provider and surface, and
that its host is one the vendored URL registry knows (a host the registry classifies
as ``unknown`` is never recorded, so it can never be served).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import novafabric.capture.hooks as hooks_pkg
from novafabric.capture.hooks._sdk_streams import API_SURFACE_EXT
from novafabric.capture.hooks._url_registry import UrlRegistry, load_url_registry
from novafabric.capture.hooks._wire_body import (
    GENERIC_WIRE_SURFACE,
    WIRE_REQUEST_EXT,
    WIRE_RESPONSE_EXT,
)
from novafabric.cli import replay as replay_cli
from novafabric.cli.main import app
from novafabric.replay import _servability
from novafabric.replay._servability import (
    SERVED_SURFACES,
    ServedExample,
    ServedSurface,
    is_servable,
    served_surface_help_items,
)

_SERVED_HEADING = "Model calls served by mocked replay from the capsule:"
_REFUSAL_LEAD = "A capsule that records a model call none of these serves"
_VENDORED_REGISTRY = Path(hooks_pkg.__file__).parent / "url_registry.yaml"
_EXAMPLES: tuple[tuple[ServedSurface, ServedExample], ...] = tuple(
    (row, example) for row in SERVED_SURFACES for example in row.examples
)


def _flat(text: str) -> str:
    """Help text with rich's box characters dropped and whitespace collapsed."""
    return re.sub(r"\s+", " ", text.replace("│", " ")).strip()


def _id(pair: tuple[ServedSurface, ServedExample]) -> str:
    return pair[1].label


@pytest.fixture(scope="module")
def help_text() -> str:
    result = CliRunner().invoke(app, ["replay", "--help"], terminal_width=100)
    assert result.exit_code == 0, result.output
    return _flat(result.output)


@pytest.fixture(scope="module")
def registry() -> UrlRegistry:
    return load_url_registry(_override_path=_VENDORED_REGISTRY)


def _served_section(help_text: str) -> str:
    start = help_text.index(_flat(_SERVED_HEADING))
    end = help_text.index(_REFUSAL_LEAD, start)
    return help_text[start:end]


def _record(system: str, surface: str) -> dict[str, Any]:
    """A recorded logical model call of *system* on *surface*, with a response."""
    if surface == GENERIC_WIRE_SURFACE:
        return {
            "gen_ai.system": system,
            "endpoint": "https://example.invalid/v1/x",
            "extensions": {
                API_SURFACE_EXT: GENERIC_WIRE_SURFACE,
                WIRE_REQUEST_EXT: {"method": "POST", "path": "/v1/x", "digest": "0" * 64},
                WIRE_RESPONSE_EXT: {"status": 200, "headers": {}, "chunks": ["{}"]},
            },
        }
    return {
        "gen_ai.system": system,
        "status": "success",
        "gen_ai.response.choices": [{"message": {"role": "assistant", "content": "ok"}}],
        "extensions": {API_SURFACE_EXT: surface},
    }


# -- the table ---------------------------------------------------------------------


def test_the_table_names_examples_for_every_row() -> None:
    assert SERVED_SURFACES, "the served-surface table is empty"
    for row in SERVED_SURFACES:
        assert row.examples, f"{row.name!r} names no example for the help"
        for example in row.examples:
            assert example.label.strip()
            assert example.api_surfaces


# -- every phrase the help names as served, derived from the table -----------------


@pytest.mark.parametrize("pair", _EXAMPLES, ids=_id)
def test_the_help_names_the_example_as_served(
    pair: tuple[ServedSurface, ServedExample], help_text: str
) -> None:
    _row, example = pair
    assert _flat(example.label) in _served_section(help_text)


@pytest.mark.parametrize("pair", _EXAMPLES, ids=_id)
def test_an_experimental_example_is_labelled_experimental(
    pair: tuple[ServedSurface, ServedExample],
) -> None:
    row, example = pair
    item = next(i for i in served_surface_help_items() if example.label in i)
    if "experimental" in (example.status, row.status):
        assert item.startswith("experimental: ")
    else:
        assert "experimental" not in item


@pytest.mark.parametrize("pair", _EXAMPLES, ids=_id)
def test_each_example_surface_is_served_by_its_row(
    pair: tuple[ServedSurface, ServedExample],
) -> None:
    row, example = pair
    for surface in example.api_surfaces:
        record = _record(example.gen_ai_system, surface)
        assert row.serves(record), f"{row.name!r} does not serve {example.label!r} ({surface})"
        assert is_servable(record)


@pytest.mark.parametrize("pair", _EXAMPLES, ids=_id)
def test_each_named_host_is_known_to_the_vendored_registry(
    pair: tuple[ServedSurface, ServedExample], registry: UrlRegistry
) -> None:
    """A host the registry calls ``unknown`` is never recorded, so never served: naming
    it in the help would be false (e.g. Cohere's current host, api.cohere.com)."""
    _row, example = pair
    if example.url is None:
        assert "registry override" in example.label
        return
    assert registry.gen_ai_system(example.url) == example.gen_ai_system


def test_the_registry_check_catches_an_unrecorded_host(registry: UrlRegistry) -> None:
    """Non-vacuity: the host check above fails for a provider host the registry does
    not classify -- the trap that made a Cohere example false."""
    assert registry.gen_ai_system("https://api.cohere.com/v2/chat") == "unknown"


def test_the_help_lists_exactly_the_rendered_items(help_text: str) -> None:
    section = _served_section(help_text)
    for item in served_surface_help_items():
        assert _flat(item) in section
    assert replay_cli.SERVED_SURFACES_PLACEHOLDER not in help_text


def test_the_rendered_list_follows_the_table(monkeypatch: pytest.MonkeyPatch) -> None:
    """Drift: a row added to the table appears in the rendered help and a removed one
    disappears -- nothing in the CLI module is hard-coded."""
    extra = ServedSurface(
        name="test-only surface",
        serves=lambda _r: False,
        examples=(
            ServedExample(
                label="Example Provider /v9/x",
                status="experimental",
                gen_ai_system="example",
                api_surfaces=("example",),
                url=None,
            ),
        ),
    )
    monkeypatch.setattr(_servability, "SERVED_SURFACES", (*SERVED_SURFACES, extra))
    assert "experimental: Example Provider /v9/x" in _flat(replay_cli.render_served_surfaces())

    monkeypatch.setattr(_servability, "SERVED_SURFACES", (extra,))
    rendered = _flat(replay_cli.render_served_surfaces())
    assert "Example Provider /v9/x" in rendered
    for _row, example in _EXAMPLES:
        assert _flat(example.label) not in rendered


# -- what the refusal paragraph describes ----------------------------------------


@pytest.mark.parametrize(
    "record",
    [
        pytest.param(
            {
                "gen_ai.system": "huggingface",
                "extensions": {
                    API_SURFACE_EXT: GENERIC_WIRE_SURFACE,
                    WIRE_REQUEST_EXT: {"method": "POST", "path": "/v1/x", "digest": "0" * 64},
                },
            },
            id="wire-no-response",
        ),
        pytest.param(
            {"gen_ai.system": "ollama", "endpoint": "http://127.0.0.1:11434/api/chat"},
            id="unmarked-ollama-older-capsule",
        ),
    ],
)
def test_a_call_without_a_recorded_response_is_not_servable(record: dict[str, Any]) -> None:
    assert not is_servable(record)


def test_the_refusal_paragraph_names_no_served_provider(help_text: str) -> None:
    """The old text listed Ollama and Hugging Face as surfaces replay cannot serve."""
    start = help_text.index(_REFUSAL_LEAD)
    paragraph = help_text[start : help_text.index("model_calls_not_servable", start)]
    for _row, example in _EXAMPLES:
        first_word = example.label.split()[0]
        if first_word[0].isupper() and first_word not in {"OpenAI-compatible"}:
            assert first_word not in paragraph, first_word

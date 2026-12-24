"""The tool calls in a model reply that the generic wire layer serves as raw bytes.

A call through an SDK seam is recorded with its tool calls named; one served at the HTTP
transport (Gemini REST, Mistral, any registry host: ``_wire_serve``) is recorded as the body
the provider sent. This reads the names from that body, and the results from the request that
follows, so a tool the workload ran itself is reported on this path too
(``_undeclared_tools``).

It reads the reply shapes of Chat Completions, Responses, Anthropic Messages and Gemini
``generateContent``, whole or streamed (server-sent events, JSON lines or a JSON array). It
looks only where those shapes keep a tool call, never into arguments or text. A body in
another shape names no tool, and that is not proof that it asked for none. Pure functions.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _items(value: Any) -> list[dict[str, Any]]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _json(text: str) -> Any:
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return None


def _documents(body: str) -> list[dict[str, Any]]:
    """The JSON objects of a reply body: one, or one per streamed event."""
    whole = _json(body)
    if whole is not None:
        return _items(whole if isinstance(whole, list) else [whole])
    lines = (line.strip().removeprefix("data:") for line in body.splitlines())
    return _items([_json(line) for line in lines if line.lstrip().startswith("{")])


def gemini_key(name: str) -> str:
    """What stands for the call id of a Gemini function call, which often has none: its
    result names the function instead."""
    return f"function:{name}"


def _gemini_parts(contents: Any, field: str, snake: str) -> Iterator[dict[str, Any]]:
    for content in _items(contents):
        for part in _items(content.get("parts")):
            found = _dict(part.get(field, part.get(snake)))
            if isinstance(found.get("name"), str) and found["name"]:
                yield found


def _calls(doc: dict[str, Any]) -> Iterator[tuple[Any, Any]]:
    for choice in _items(doc.get("choices")):  # Chat Completions
        for call in _items(_dict(choice.get("message", choice.get("delta"))).get("tool_calls")):
            yield call.get("id"), _dict(call.get("function")).get("name")
    # Responses: the whole reply, or the event that completes it or one of its items.
    output = _items(_dict(doc.get("response", doc)).get("output"))
    for item in [*output, _dict(doc.get("item"))]:
        if item.get("type") == "function_call":
            yield item.get("call_id"), item.get("name")
    for block in [*_items(doc.get("content")), _dict(doc.get("content_block"))]:  # Anthropic
        if block.get("type") == "tool_use":
            yield block.get("id"), block.get("name")
    candidates = [c.get("content") for c in _items(doc.get("candidates"))]
    for call in _gemini_parts(candidates, "functionCall", "function_call"):
        yield gemini_key(call["name"]), call["name"]


def wire_tool_calls(chunks: list[str]) -> list[dict[str, Any]]:
    """The tool calls (``id``, ``name``) the served body asks for, each id once."""
    calls: dict[Any, dict[str, Any]] = {}
    for doc in _documents("".join(chunks)):
        for call_id, name in _calls(doc):
            if isinstance(name, str) and name:
                known = call_id if isinstance(call_id, str) and call_id else None
                # A stream repeats a call in several events; one with no id is kept apart.
                calls.setdefault(known or len(calls), {"id": known, "name": name})
    return list(calls.values())


def gemini_results(request: Any) -> dict[str, Any]:
    """:func:`gemini_key` -> the function result a ``generateContent`` request sends back."""
    return {
        gemini_key(part["name"]): part.get("response")
        for part in _gemini_parts(
            _dict(request).get("contents"), "functionResponse", "function_response"
        )
    }

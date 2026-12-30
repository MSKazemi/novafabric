# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Record message fields from a span's ``gen_ai.input`` / ``output.messages``.

Current OTel emitters send the conversation under those two names, the model-call
schema requires ``gen_ai.request.messages`` and ``gen_ai.response.choices``. They
are made here for a record that stores content, and only when every message
converts without a guess or a loss: one that does not leaves the field absent, as
before. The attributes as sent stay on the record.

A source may send the two required names itself, often as JSON text. A record field holds only
what the model-call schema accepts: another value is left under ``otlp.unmapped`` as sent, and a
JSON text of an accepted list is also written as the field.

A tool record's ``arguments`` and ``result`` are made the same way from
``gen_ai.tool.call.arguments`` / ``.result``, when the value is an object.
"""

from __future__ import annotations

import functools
import json
import math
from importlib import resources
from typing import Any

from novafabric._json_depth import check_nesting
from novafabric._jsonschema_offline import offline_validator
from novafabric._utf8 import encodable
from novafabric.capture.hooks._finish_reason import known_finish_reason

__all__ = ["MessageFields"]

_ROLES = ("system", "user", "assistant", "tool", "developer")
#: The record fields a source can also send under their own names.
SENT_FIELDS = ("gen_ai.request.messages", "gen_ai.response.choices")


@functools.cache
def _validator(name: str) -> Any:
    """What the model-call schema accepts for the field *name*."""
    path = resources.files("novafabric.schemas").joinpath("model-call.schema.json")
    schema = json.loads(path.read_text(encoding="utf-8"))
    return offline_validator({"$defs": schema["$defs"], **schema["properties"][name]})


def _fits(name: str, value: Any) -> bool:
    try:
        return bool(_validator(name).is_valid(value))
    except RecursionError:
        return False


def _refuse(literal: str) -> float:
    raise ValueError(f"not a JSON number: {literal}")


def _finite(literal: str) -> float:
    number = float(literal)  # "1e999" parses to infinity
    return number if math.isfinite(number) else _refuse(literal)


def _tool_answer(role: str, name: Any, part: dict[str, Any]) -> dict[str, Any] | None:
    """A ``tool`` message from a ``tool_call_response`` part.

    A result that is not text is written as its JSON text, as a tool message carries it.
    """
    key = "result" if "result" in part else "response"
    if role != "tool" or name is not None or part.keys() != {"type", "id", key}:
        return None
    call, answer = part["id"], part[key]
    if not isinstance(call, str):
        return None
    if not isinstance(answer, str):
        try:
            answer = json.dumps(answer, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError, RecursionError):
            return None
    return {"role": "tool", "content": answer, "tool_call_id": call}


class MessageFields:
    """Makes the content fields of the call records of one export.

    *items* bounds what the JSON strings of the whole export may parse into: the
    result is kept on the records, and a small string can hold very many values.
    """

    def __init__(self, items: int) -> None:
        self._items = items

    def of(self, event: dict[str, Any]) -> dict[str, Any]:
        """The fields *event* lacks and its sent messages give in full."""
        made: dict[str, Any] = {}
        if "gen_ai.request.messages" not in event:
            request = self._request(event)
            if request is not None:
                made["gen_ai.request.messages"] = request
        if "gen_ai.response.choices" not in event:
            choices = self._choices(event)
            if choices is not None:
                made["gen_ai.response.choices"] = choices
        clean: dict[str, Any] = encodable(made)  # a parsed string can hold a lone surrogate
        return clean

    def not_fields(self, event: dict[str, Any]) -> list[str]:
        """The names in *event* whose sent value the schema does not accept as the field."""
        return [name for name in SENT_FIELDS if name in event and not _fits(name, event[name])]

    def from_text(self, name: str, sent: Any) -> Any:
        """The field *name* from *sent*, a JSON text of a value it accepts; ``None`` otherwise."""
        if not isinstance(sent, str):
            return None
        parsed = self._parsed(sent)
        return encodable(parsed) if parsed is not None and _fits(name, parsed) else None

    def of_tool(self, sent: dict[str, Any]) -> dict[str, Any]:
        """A tool record's ``arguments`` and ``result`` from the attributes *sent*.

        The record schema takes an object. Another value is left as sent, never wrapped.
        """
        made: dict[str, Any] = {}
        for name in ("arguments", "result"):
            value = self._parsed(sent.get(f"gen_ai.tool.call.{name}"))
            if isinstance(value, dict):
                made[name] = value
        clean: dict[str, Any] = encodable(made)
        return clean

    def _parsed(self, value: Any) -> Any:
        """*value*, parsed when it is a JSON string; ``None`` when it cannot be."""
        if not isinstance(value, str):
            return value
        # Counted before parsing. Brackets and commas in prose count too.
        items = value.count("{") + value.count("[") + value.count(",")
        if items > self._items:
            return None
        self._items -= items
        try:
            parsed = json.loads(value, parse_constant=_refuse, parse_float=_finite)
            check_nesting(parsed)
        except (ValueError, RecursionError):
            return None
        return parsed

    def _list(self, value: Any) -> list[Any]:
        parsed = self._parsed(value)
        return parsed if isinstance(parsed, list) else []

    def _request(self, event: dict[str, Any]) -> list[dict[str, Any]] | None:
        sent = self._list(event.get("gen_ai.input.messages"))
        if not sent:
            return None
        messages = [self._message(message) for message in sent]
        # Instructions sent apart from the history are part of the request.
        if "gen_ai.system_instructions" in event:
            messages.insert(0, self._instructions(event["gen_ai.system_instructions"]))
        whole = [message for message in messages if message is not None]
        return whole if len(whole) == len(messages) else None

    def _instructions(self, value: Any) -> dict[str, Any] | None:
        parts = self._parsed(value)
        if isinstance(parts, list):
            return self._message({"role": "system", "parts": parts})
        return {"role": "system", "content": value} if isinstance(value, str) else None

    def _choices(self, event: dict[str, Any]) -> list[dict[str, Any]] | None:
        sent = self._list(event.get("gen_ai.output.messages"))
        if not sent:
            return None
        reported = event.get("gen_ai.response.finish_reasons", [])
        choices: list[dict[str, Any]] = []
        for index, output in enumerate(sent):
            message = self._message(output, also=("finish_reason",))
            if message is None or message["role"] != "assistant":
                return None
            own = output.get("finish_reason")
            if own is None:
                # null is the schema's "no reason was delivered"; never "stop".
                reason = reported[index] if len(reported) == len(sent) else None
            else:
                reason = known_finish_reason(own) if isinstance(own, str) else None
                if reason is None:
                    return None
            choices.append({"index": index, "message": message, "finish_reason": reason})
        return choices or None

    def _message(self, sent: Any, also: tuple[str, ...] = ()) -> dict[str, Any] | None:
        """One schema ``Message``, or ``None`` when *sent* would not survive as one."""
        if not isinstance(sent, dict):
            return None
        body = sent.keys() & {"parts", "content"}
        role, name = sent.get("role"), sent.get("name")
        if (
            len(body) != 1
            or sent.keys() - {"role", "name", "parts", "content", *also}
            or not isinstance(role, str)
            or role not in _ROLES
            or not isinstance(name, str | None)
        ):
            return None
        named = {} if name is None else {"name": name}
        if "content" in body:
            text = sent["content"]
            return {"role": role, "content": text, **named} if isinstance(text, str) else None
        parts = sent["parts"]
        if not isinstance(parts, list) or not parts:
            return None
        texts: list[str] = []
        calls: list[dict[str, Any]] = []
        for part in parts:
            if not isinstance(part, dict):
                return None
            kind = part.get("type")
            if kind == "text" and part.keys() == {"type", "content"}:
                if not isinstance(part["content"], str):
                    return None
                texts.append(part["content"])
            elif kind == "tool_call" and role == "assistant":
                call = self._tool_call(part)
                if call is None:
                    return None
                calls.append(call)
            elif kind == "tool_call_response" and len(parts) == 1:
                return _tool_answer(role, name, part)
            else:
                return None
        content: Any = None
        if len(texts) == 1:
            content = texts[0]
        elif texts:
            content = [{"type": "text", "text": text} for text in texts]
        requested = {"tool_calls": calls} if calls else {}
        return {"role": role, "content": content, **named, **requested}

    def _tool_call(self, part: dict[str, Any]) -> dict[str, Any] | None:
        if part.keys() != {"type", "id", "name", "arguments"}:
            return None
        call, name = part["id"], part["name"]
        arguments = self._parsed(part["arguments"])
        if not (isinstance(call, str) and isinstance(name, str) and isinstance(arguments, dict)):
            return None
        return {"id": call, "name": name, "arguments": arguments}

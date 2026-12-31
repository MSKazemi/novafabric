"""Canonical arguments and the JSON result codec for ``record.tool`` (ADR-0306 D3, D6).

Applied identically at capture (``hooks/_python_tool``) and in a mocked replay
(``replay/_dispatcher``), so a replayed call and its record hash the same way.
Pure functions, no import-time IO, and nothing here ever imports, unpickles or
evaluates a name taken from a capsule: a value is JSON-native or it is refused.
"""

from __future__ import annotations

import dataclasses
import hashlib
import inspect
import json
import math
import os
from dataclasses import dataclass
from typing import Any

from novafabric.capture._tool_scope import WITHIN_TOOL_CALL_EXT as WITHIN_TOOL_CALL_EXT

#: Surface marker written into a python-surface record's ``extensions``.
TOOL_SURFACE_EXT = "io.novafabric.tool_surface"
TOOL_SURFACE_PYTHON_FUNCTION = "python.function"
#: Surface marker of a Google ADK tool call recorded through the NovaFabric ADK
#: tool plugin (ADR-0306 slice 3, ``adapters/_adk_tool_seam``).
TOOL_SURFACE_ADK_TOOL = "google.adk.tool"
#: Surface marker of an OpenAI Agents SDK function-tool call recorded through
#: ``wrap_tools`` (ADR-0306 slice 3, ``adapters/_oai_tool_seam``).
TOOL_SURFACE_OPENAI_AGENTS_TOOL = "openai.agents.tool"
#: Surface marker of a LangChain ``BaseTool`` call recorded through
#: ``langchain_tools.wrap_tools`` (ADR-0306 slice 3, ``adapters/_langchain_tool_seam``)
#: -- or by the seam's observer, for a tool that was not wrapped.
TOOL_SURFACE_LANGCHAIN_TOOL = "langchain.tool"
#: Surface marker of a Pydantic AI tool call recorded through
#: ``pydantic_ai.make_tool_capability`` (ADR-0306 slice 3, ``adapters/_pydantic_ai_tool_seam``).
TOOL_SURFACE_PYDANTIC_AI_TOOL = "pydantic_ai.tool"
#: How a LangChain record was captured: ``"wrap_tools"`` (a declared tool) or
#: ``"observed"`` (not wrapped: recorded by the seam's observer and, since the
#: ADR-0306 r3 amendment, served like a wrapped record, gated as mutation class
#: ``unknown``). Absent on older records.
LANGCHAIN_SEAM_EXT = "io.novafabric.langchain_tool_seam"
LANGCHAIN_SEAM_WRAPPED = "wrap_tools"
LANGCHAIN_SEAM_OBSERVED = "observed"
#: The same for an OpenAI Agents SDK record: ``"wrap_tools"`` or ``"observed"``
#: (a ``FunctionTool`` not passed through ``openai_agents.wrap_tools``, seen by
#: the seam's observer; ADR-0306 r3 amendment). Absent on older records.
OPENAI_AGENTS_SEAM_EXT = "io.novafabric.openai_agents_tool_seam"
QUALNAME_EXT = "io.novafabric.tool_qualname"
RESULT_CODEC_EXT = "io.novafabric.result_codec"
NOT_SERVABLE_REASON_EXT = "io.novafabric.not_servable_reason"
RESULT_DIGEST_EXT = "io.novafabric.result_digest"
IGNORED_ARGUMENTS_EXT = "io.novafabric.ignored_arguments"
EXCEPTION_BUILTIN_EXT = "io.novafabric.exception_builtin"
#: ``true`` on a LangChain record whose ``status`` is ``error`` because the tool
#: *returned* an error ``ToolMessage``: nothing was raised and the value is kept,
#: so replay serves it like any other result. Absent on older records.
RETURNED_ERROR_EXT = "io.novafabric.tool_returned_error"
NESTED_RECORDS_EXT = "io.novafabric.nested_records"
#: Written only when payload capture was off: the digest replay matches on,
#: because the arguments themselves were not recorded.
ARGUMENTS_DIGEST_EXT = "io.novafabric.arguments_digest"

CODEC_JSON = "json-v1"
CODEC_NOT_SERVABLE = "not-servable"

#: Block a content policy adds to a record (``capture/_content_projection`` and
#: ``capture/_tool_content_projection``, internal and experimental).
CONTENT_EXT = "io.novafabric.content"
#: Why a withheld tool record is never served; also what replay says about it.
WITHHELD_TOOL_REASON = (
    "the content of this tool call is withheld in this capsule, so there is no "
    "recorded answer to serve"
)

#: Env var for the result size cap (ADR-0306 D9; default 1 MiB, open question 6).
RESULT_MAX_BYTES_ENV = "NOVAFABRIC_TOOL_RESULT_MAX_BYTES"
DEFAULT_RESULT_MAX_BYTES = 1024 * 1024
#: Largest result whose (redacted) digest is computed when the value is not kept.
RESULT_DIGEST_MAX_BYTES = 64 * 1024

#: The ADR-0012 mutation classes, in ladder order.
MUTATION_CLASSES: tuple[str, ...] = (
    "none",
    "read-only",
    "idempotent-write",
    "non-idempotent-write",
    "external-side-effect",
    "unknown",
)


def is_withheld_tool_record(record: Any) -> bool:
    """Whether *record* is a tool call that a content policy stored without its content."""
    if not isinstance(record, dict) or "tool_name" not in record:
        return False
    extensions = record.get("extensions")
    block = extensions.get(CONTENT_EXT) if isinstance(extensions, dict) else None
    return (
        isinstance(block, dict)
        and block.get("content_stored") is False
        and record.get("arguments") == {}
        and record.get("result") is None
    )


#: ``nova mcp-proxy`` omitted a message too large or too deep from this record: ``request``,
#: ``response`` or ``request,response``.
RECORD_TRUNCATED_EXT = "io.novafabric.record_truncated"
#: Digest of the definition an MCP server last offered (``tools/list``) for the tool
#: before the call, or ``unknown`` when it offered none (``capture/_mcp_offer``).
#: Absent on older records.
MCP_TOOL_DEFINITION_EXT = "io.novafabric.mcp_tool_definition_digest"
TRUNCATED_TOOL_REASON = "the recording omitted a message over its size or nesting limit"
NOT_REPORTED_TOOL_REASON = "the record does not hold the call's arguments or result"


#: ``error.type`` of an MCP ``tools/call`` answered with a ``resultType`` NovaFabric does
#: not know. MCP 2026-07-28 (basic) lets an extension add values, and has a client treat
#: one it does not recognise as invalid. The recorder cannot tell which case it is.
MCP_UNKNOWN_RESULT_TYPE = "McpUnknownResultType"
UNKNOWN_RESULT_TYPE_REASON = (
    "the server answered with a resultType that is not known to NovaFabric"
)


def unservable_tool_record_reason(record: Any) -> str | None:
    """Why *record* holds no answer a replay could serve: it was withheld, cut, does
    not hold the call's arguments or result, or is of a ``resultType`` that is not
    known."""
    if is_withheld_tool_record(record):
        return WITHHELD_TOOL_REASON
    extensions = record.get("extensions") if isinstance(record, dict) else None
    if isinstance(extensions, dict) and extensions.get(RECORD_TRUNCATED_EXT):
        return TRUNCATED_TOOL_REASON
    if isinstance(record, dict) and _lacks_call_or_answer(record):
        return NOT_REPORTED_TOOL_REASON
    error = record.get("error") if isinstance(record, dict) else None
    if (
        isinstance(error, dict) and error.get("type") == MCP_UNKNOWN_RESULT_TYPE
        and record.get("transport") == "mcp"
    ):
        return UNKNOWN_RESULT_TYPE_REASON
    return None


class NotJSONRepresentable(ValueError):
    """A value has no faithful JSON form; ``where`` names it for the user."""

    def __init__(self, where: str, why: str) -> None:
        super().__init__(f"{where} {why}")
        self.where = where
        self.why = why


def _lacks_call_or_answer(record: dict[str, Any]) -> bool:
    """Whether *record* leaves out what it was called with, or what a successful
    call returned. Absent is unknown: never served as empty."""
    if "tool_name" not in record:
        return False  # not a tool call
    extensions = record.get("extensions")
    digest_only = isinstance(extensions, dict) and ARGUMENTS_DIGEST_EXT in extensions
    if "arguments" not in record and not digest_only:
        return True
    return record.get("status") == "success" and "result" not in record


def normalized_arg_hash(arguments: Any) -> str:
    """Order-insensitive digest of tool arguments (ADR-0300 D6).

    ``None`` is the same as ``{}`` (the MCP hook records ``arguments or {}``);
    any other value is hashed as itself -- a non-dict is never collapsed into
    ``{}``, which would make unrelated calls collide. ``replay._contract``
    re-exports this: one definition for capture and replay.
    """
    if arguments is None:
        arguments = {}
    canonical = json.dumps(
        arguments, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )
    # surrogatepass: a lone surrogate (legal in JSON) must hash, not raise.
    return hashlib.sha256(canonical.encode("utf-8", "surrogatepass")).hexdigest()[:32]


def json_native(value: Any, where: str) -> Any:
    """Return *value* unchanged if it is JSON-native, else raise.

    JSON-native: exactly ``None``, ``bool``, ``int``, finite ``float``, ``str``,
    and ``list``/``dict`` (``str`` keys) of those -- subclasses excluded. A
    tuple, set, bytes, enum, non-``str`` key, non-finite float or any other
    object raises: JSON would change its type or cannot hold it, so serving it
    back would not be the recorded value.

    The error is stored and shown at every capture level. It holds *where* and the
    type found, never the path to it: a key is content.
    """
    why = _not_native(value, "is")
    if why is not None:
        raise NotJSONRepresentable(where, why)
    return value


def _not_native(value: Any, verb: str) -> str | None:
    """What in *value* is not JSON-native, else ``None``; *verb* is ``holds`` inside it."""
    kind = type(value)
    if value is None or kind in (bool, str, int):
        return None
    if kind is float:
        return None if math.isfinite(value) else f"{verb} the non-finite float {value!r}"
    if kind is list or kind is dict:
        if kind is dict:
            for key in value:
                if type(key) is not str:
                    return f"has a non-str key of type {type(key).__name__}"
        for item in value.values() if kind is dict else value:
            why = _not_native(item, "holds")
            if why is not None:
                return why
        return None
    if isinstance(value, tuple):
        return f"{verb} a tuple, which JSON would turn into a list"
    return f"{verb} a {kind.__name__}, not a JSON value"


def _argument_value(value: Any, where: str) -> Any:
    """Canonical form of one argument (D6): pydantic models and dataclasses are
    decoded from the live object, never from a type name; the rest must be
    JSON-native."""
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump) and not isinstance(value, type):
        try:
            return json_native(model_dump(mode="json"), where)
        except NotJSONRepresentable:
            raise
        except Exception as exc:  # noqa: BLE001 -- an odd model_dump is a refusal
            # The type only: the text can quote the argument.
            why = f"could not be dumped ({type(exc).__name__})"
            raise NotJSONRepresentable(where, why) from exc
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return json_native(dataclasses.asdict(value), where)
    return json_native(value, where)


@dataclass(frozen=True)
class CanonicalCall:
    """A call bound to its signature (D6), or why it could not be."""

    #: Canonical arguments, or ``None`` when ``not_canonical`` is set.
    arguments: dict[str, Any] | None
    #: Names the parameter that is not JSON-representable.
    not_canonical: str | None = None

    @property
    def digest(self) -> str | None:
        """The matching digest: over the arguments **after** secret redaction.

        See :func:`redacted_arguments_digest`.
        """
        return None if self.arguments is None else redacted_arguments_digest(self.arguments)

    @property
    def raw_digest(self) -> str | None:
        """ADR-0300's raw digest, for the matcher's exact tier only.

        Computed in memory at replay and never written anywhere: a digest of a raw
        value is a guessing oracle for a secret inside it (NF-166).
        """
        return None if self.arguments is None else normalized_arg_hash(self.arguments)


def redact_for_digest(value: Any, *, pack: str | None = None) -> Any:
    """*value* with every ADR-0009 rule match masked as ``[REDACTED:<rule>]``.

    Same rule pack and placeholder as the capsule scanner
    (``secrets.redact_json_strings``). Every digest this module produces, and every
    digest replay matches on, is taken over this form: a digest of a raw value is an
    offline guessing oracle for a low-entropy secret inside it (the NF-166 lesson),
    and a detected secret must contribute only its placeholder. Applying it to an
    already-redacted value changes nothing, so capture and replay agree whether or
    not the capsule was sealed.

    *pack* is for replay only: the version of the rules the capsule was recorded with
    (``replay/_recorded_pack.py``). A digest made with it is compared, never written.
    """
    from novafabric.capture.secrets import redact_json_strings

    return redact_json_strings(value, pack=pack)


def redacted_arguments_digest(arguments: Any, *, pack: str | None = None) -> str:
    """``normalized_arg_hash`` over :func:`redact_for_digest` of *arguments*.

    Used for the python surface on both sides: the payloads-off
    ``io.novafabric.arguments_digest`` at capture, and the live call and every
    stored record at replay (redact-then-hash, ADR-0306 D12.3, python surface).
    """
    return normalized_arg_hash(redact_for_digest(arguments, pack=pack))


def legacy_nested_reason(nested: int) -> str:
    """The not-servable reason slice-1 capture wrote for a boundary with nested records.

    Nesting alone no longer makes a record unservable (ADR-0306 slice 4): replay
    serves the boundary and consumes its nested records as *covered*. A capsule
    captured before that carries this exact text as its only reason; replay
    recognises it (``_contract.not_servable_reason``) so the capsule needs no
    re-capture. Do not change the text.
    """
    return (
        f"{nested} model/tool record(s) were written inside this boundary; "
        "serving it would leave them unrequested (nested boundaries are "
        "served from slice 3)"
    )


def seam_nested_reason(subject: str, nested: int) -> str:
    """The not-servable reason a framework tool seam writes for a call whose body
    made *nested* model/tool records (``_adk_tool_seam.AdkToolHook.build_record``).

    *subject* is the hook's ``SUBJECT`` (``"ADK tool"``, ``"Agents SDK tool"``,
    ``"LangChain tool"``). No seam writes it any more (ADR-0306 r3b for
    LangChain, r3c for ADK and the Agents SDK): replay serves such a call and
    covers its nested records, as slice 4 does for ``record.tool``. A record
    captured before that carries this exact text, and replay strips it
    (``_contract.not_servable_reason``). Do not change the text.
    """
    return (
        f"{nested} model/tool record(s) were written inside this {subject} call; "
        "serving it would leave them unrequested (nested-call coverage is not "
        "implemented)"
    )


#: The not-servable reason round-2 capture wrote on every *observed* LangChain
#: record (ADR-0306 r2 amendment, D-LC2), alone or followed by ``"; "`` and the
#: record's real reasons. It was policy ("declared tools only"), not data: the
#: ADR-0306 r3 amendment serves observed records, so replay strips this text
#: (``_contract.not_servable_reason``) and a record whose only reason it was is
#: servable without a re-capture. Do not change the text.
LEGACY_NOT_WRAPPED_REASON = (
    "the LangChain tool was not passed through "
    "novafabric.adapters.langchain_tools.wrap_tools: mocked replay serves only "
    "declared tools (ADR-0306 D1) and re-executes this one live, counted in "
    "tool_calls_live"
)


def echo_digest(value: Any, *, pack: str | None = None) -> str:
    """``sha256:`` over the canonical JSON of a secret-redacted tool-result echo.

    Used by the D10 echo check on both sides -- the recorded request message and
    the replayed one -- so a secret the capsule scanner masked at seal compares
    equal to the raw value the live function returned. Values that are not JSON
    (an SDK message object) are converted with ``model_dump`` or ``str`` first;
    nothing is imported or evaluated.
    """
    return _digest(
        json.dumps(
            redact_for_digest(_plain(value), pack=pack), sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, default=str,
        )
    )


def _plain(value: Any, depth: int = 0) -> Any:
    """A JSON-like copy of *value*: SDK objects through ``model_dump(mode="json")``."""
    if depth > 32:
        return str(value)
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, dict):
        return {str(k): _plain(v, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v, depth + 1) for v in value]
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump) and not isinstance(value, type):
        try:
            return _plain(model_dump(mode="json", exclude_none=True), depth + 1)
        except Exception:  # noqa: BLE001 -- an odd object is compared by its str
            return str(value)
    return str(value)


def canonical_call(
    signature: inspect.Signature,
    ignore: frozenset[str],
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> CanonicalCall:
    """Bind ``args``/``kwargs`` and canonicalise them (D6 rule 1).

    Raises :class:`TypeError` when the call does not bind -- the function would
    raise the same error before its body runs.
    """
    bound = signature.bind(*args, **kwargs)
    bound.apply_defaults()
    out: dict[str, Any] = {}
    for name, value in bound.arguments.items():
        if name in ignore:
            continue
        kind = signature.parameters[name].kind
        try:
            if kind is inspect.Parameter.VAR_POSITIONAL:
                out[name] = [_argument_value(v, f"argument `{name}`") for v in value]
            elif kind is inspect.Parameter.VAR_KEYWORD:
                out[name] = {
                    str(k): _argument_value(v, f"argument `{name}`")
                    for k, v in value.items()
                }
            else:
                out[name] = _argument_value(value, f"argument `{name}`")
        except NotJSONRepresentable as exc:
            return CanonicalCall(
                arguments=None,
                not_canonical=(
                    f"{exc.where} {exc.why}; it is not JSON-representable -- exclude it "
                    f"with ignore=({name!r},)"
                ),
            )
        except Exception as exc:  # noqa: BLE001 -- the call bound; this is canonicalisation
            # Review capture-runners-07: e.g. ``dataclasses.asdict`` deep-copying a
            # field that holds a lock or a client raises TypeError. Only binding may
            # raise from here; anything later makes the record not servable.
            return CanonicalCall(
                arguments=None,
                not_canonical=(
                    f"argument `{name}` could not be canonicalised ({type(exc).__name__}) "
                    f"-- exclude it with ignore=({name!r},)"
                ),
            )
    return CanonicalCall(arguments=out)


def result_max_bytes() -> int:
    raw = os.environ.get(RESULT_MAX_BYTES_ENV, "")
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_RESULT_MAX_BYTES
    return value if value >= 0 else DEFAULT_RESULT_MAX_BYTES


@dataclass(frozen=True)
class EncodedResult:
    """What capture keeps of a returned value (D3)."""

    #: ``{"value": <JSON>}``, or ``None`` when the value is not kept.
    result: dict[str, Any] | None
    codec: str
    reason: str | None
    digest: str | None


def _digest(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def _redacted_digest(value: Any, pack: str | None = None) -> str:
    """``sha256:`` over the canonical JSON of the secret-redacted value (NF-166)."""
    return _digest(
        json.dumps(
            redact_for_digest(value, pack=pack),
            sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        )
    )


def encode_result(
    value: Any, *, keep_value: bool, pack: str | None = None
) -> EncodedResult:
    """Encode a tool's return value: JSON only, bounded by the size cap.

    A non-JSON-native value is recorded as not servable, with why. The digest is
    taken over the **secret-redacted** value, never the raw one, and only where it
    stands in for a value that is not kept -- payload capture off. When the value
    is kept it is the evidence (and the capsule scanner redacts it at seal), so no
    digest is computed; over the size cap neither is kept, because redacting an
    unbounded result just to digest it is unbounded work in the workload. *pack* as for
    :func:`redact_for_digest`.
    """
    try:
        json_native(value, "the result")
    except NotJSONRepresentable as exc:
        return EncodedResult(
            result=None, codec=CODEC_NOT_SERVABLE,
            reason=f"{exc.where} {exc.why} (slice 1 serves JSON-native results only)",
            digest=None,
        )
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    cap = result_max_bytes()
    size = len(text.encode())
    if size > cap:
        return EncodedResult(
            result=None, codec=CODEC_NOT_SERVABLE,
            reason=(
                f"the result is {size} bytes, over the {cap}-byte cap "
                f"({RESULT_MAX_BYTES_ENV}); neither the value nor a digest was kept"
            ),
            digest=None,
        )
    if not keep_value:
        # Redaction runs in the workload (the ADR-0009 pack), from about 0.4 ms per KiB
        # of plain prose to about 18 ms per KiB of many short strings, so the stand-in
        # digest is bounded: a larger result keeps no digest at all.
        digest = _redacted_digest(value, pack) if size <= RESULT_DIGEST_MAX_BYTES else None
        return EncodedResult(result=None, codec=CODEC_NOT_SERVABLE, reason=None, digest=digest)
    return EncodedResult(result={"value": value}, codec=CODEC_JSON, reason=None, digest=None)


def decode_result(record: dict[str, Any]) -> tuple[bool, Any]:
    """``(True, value)`` for a servable success record, else ``(False, None)``.

    Never imports or evaluates anything: the value is the JSON the record holds.
    """
    ext = record.get("extensions")
    if not isinstance(ext, dict) or ext.get(RESULT_CODEC_EXT) != CODEC_JSON:
        return False, None
    result = record.get("result")
    if not isinstance(result, dict) or "value" not in result:
        return False, None
    return True, result["value"]

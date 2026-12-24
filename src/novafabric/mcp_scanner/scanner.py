from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from novafabric import _bounded_yaml
from novafabric._decode_error import without_document
from novafabric.mcp_scanner.models import RiskFinding, ScanReport, ToolRiskSummary
from novafabric.mcp_scanner.risk_rules import (
    ALL_RULES,
    MAX_SCHEMA_DEPTH,
    SCHEMA_KEYS,
    BaseRiskRule,
    schema_texts,
    tool_name,
)


class ManifestError(ValueError):
    """The document is not an MCP manifest this scanner can read: nothing was scanned."""


def extract_tools(manifest: Any) -> tuple[str, str, list[dict[str, Any]]]:
    """``(server_name, version, tools)`` from a manifest or a ``tools/list`` response.

    Accepts a top-level ``tools`` list, or the MCP ``tools/list`` JSON-RPC response
    (``{"result": {"tools": [...]}}``). Anything else — not an object, no ``tools``
    list, a tool that is not an object — raises :class:`ManifestError`: a document
    the scanner did not read must never report "0 findings" (review cli-b-08).
    """
    if not isinstance(manifest, dict):
        raise ManifestError(
            "an MCP manifest is a JSON/YAML object with a `tools` list, not a "
            f"{type(manifest).__name__}: nothing was scanned"
        )
    holder = manifest
    if "tools" not in manifest and isinstance(manifest.get("result"), dict):
        holder = manifest["result"]  # a tools/list response
    tools = holder.get("tools")
    if not isinstance(tools, list):
        raise ManifestError(
            "no `tools` list found (expected a top-level `tools` array, or a tools/list "
            "response with `result.tools`): nothing was scanned"
        )
    for i, tool in enumerate(tools):
        if not isinstance(tool, dict):
            raise ManifestError(f"`tools[{i}]` is not an object: nothing was scanned")
    return str(manifest.get("name", "unknown")), str(manifest.get("version", "unknown")), tools


def _repeated_key(key: object) -> ManifestError:
    return ManifestError(
        f"the key {str(key)[:80]!r} appears twice in one object, so what the manifest "
        "declares depends on the parser: nothing was scanned"
    )


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise _repeated_key(key)
        out[key] = value
    return out


def refuse_repeated_keys(document: bytes) -> None:
    """Raise :class:`ManifestError` when a JSON *document* repeats a key in one object.

    For a caller that receives the manifest already parsed: parsing keeps one of the
    values, so only the original bytes show the repeat. A document that is not JSON
    is left to that caller's own parser to refuse.
    """
    try:
        json.loads(document, object_pairs_hook=_unique_keys)
    except ManifestError:
        raise
    except RecursionError:
        raise ManifestError("the manifest is nested too deeply: nothing was scanned") from None
    except ValueError:
        return


class _UniqueKeyLoader(_bounded_yaml.BoundedSafeLoader):
    # Checked on the composed node, before merge keys (which may repeat) are applied.
    def compose_mapping_node(self, anchor: Any) -> yaml.MappingNode:
        node = super().compose_mapping_node(anchor)
        seen: set[tuple[str, str]] = set()
        for key, _ in node.value:
            if not isinstance(key, yaml.ScalarNode) or key.tag == "tag:yaml.org,2002:merge":
                continue
            if (key.tag, key.value) in seen:
                raise _repeated_key(key.value)
            seen.add((key.tag, key.value))
        return node


def _load_yaml(text: str) -> Any:
    loader = _UniqueKeyLoader(text)
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


def _has_more_pages(manifest: dict[str, Any]) -> bool:
    """True for a ``tools/list`` page that is not the last one.

    Any ``nextCursor`` counts, the empty string included: a cursor is opaque.
    """
    return any(
        isinstance(holder, dict) and holder.get("nextCursor") is not None
        for holder in (manifest, manifest.get("result"))
    )


class RiskScanner:
    def __init__(self, rules: list[BaseRiskRule] | None = None) -> None:
        self._rules = rules if rules is not None else ALL_RULES

    def scan(self, manifest: dict[str, Any]) -> ScanReport:
        """Scan *manifest*; raises :class:`ManifestError` when it has no tools list."""
        server_name, version, raw_tools = extract_tools(manifest)
        tool_summaries: list[ToolRiskSummary] = []
        incomplete: list[str] = []
        if _has_more_pages(manifest):
            incomplete.append(
                "the tools/list response has a nextCursor: the tools on later pages "
                "are not in this document and were not scanned"
            )
        for tool in raw_tools:
            for key in SCHEMA_KEYS:
                if schema_texts(tool.get(key))[1]:
                    incomplete.append(
                        f"tool {tool_name(tool)!r}: {key} nests deeper than "
                        f"{MAX_SCHEMA_DEPTH} levels; the text below that was not examined"
                    )
            findings: list[RiskFinding] = []
            for rule in self._rules:
                findings.extend(rule.check(tool))
            tool_summaries.append(
                ToolRiskSummary(
                    tool_name=tool_name(tool),
                    findings=findings,
                )
            )
        return ScanReport(
            server_name=server_name,
            tools=tool_summaries,
            incomplete=incomplete,
            metadata={
                "manifest_version": version,
                "tool_count": len(raw_tools),
                "rules_applied": len(self._rules),
            },
        )

    def scan_file(self, path: Path) -> ScanReport:
        """Scan a JSON/YAML manifest file.

        One that cannot be read or parsed is a :class:`ManifestError`.
        """
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            without_document(exc)  # it stays behind as the context
            raise ManifestError(f"{path.name} is not UTF-8 text") from None
        except OSError as exc:
            raise ManifestError(f"{path.name} cannot be read: {exc.strerror}") from None
        try:
            if path.suffix in {".yaml", ".yml"}:
                manifest = _load_yaml(text)
            else:
                manifest = json.loads(text, object_pairs_hook=_unique_keys)
        except (json.JSONDecodeError, yaml.YAMLError) as exc:
            raise ManifestError(f"{path.name} is not valid JSON/YAML: {exc}") from None
        except RecursionError:
            raise ManifestError(f"{path.name} is nested too deeply: nothing was scanned") from None
        except ManifestError:  # a repeated key, already worded
            raise
        except ValueError as exc:  # an integer longer than Python converts
            raise ManifestError(f"{path.name} cannot be parsed: {exc}") from None
        try:
            return self.scan(manifest)
        except RecursionError:  # parsed, but too deep for a rule to turn into text
            raise ManifestError(f"{path.name} is nested too deeply: nothing was scanned") from None

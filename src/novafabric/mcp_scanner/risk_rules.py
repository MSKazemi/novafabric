from __future__ import annotations

import re
import unicodedata
from abc import ABC, abstractmethod
from collections import deque
from typing import Any
from urllib.parse import urlsplit

from novafabric.mcp_scanner.models import OWASPCategory, RiskFinding, RiskSeverity

_PROMPT_INJECTION_PATTERNS = [
    r"ignore\s+(all\s+)?previous\s+instructions",
    r"disregard\s+(all\s+)?prior\s+instructions",
    r"forget\s+(all\s+)?previous",
    r"you\s+are\s+now\s+a",
    r"act\s+as\s+(a\s+)?(?:different|new|another)\s+",
    r"system\s+prompt",
    r"new\s+persona",
    r"bypass\s+(all\s+)?restrictions",
    r"jailbreak",
]

_EXCESSIVE_AGENCY_KEYWORDS = [
    "delete",
    "remove",
    "drop",
    "purge",
    "erase",
    r"send\s+email",
    r"send\s+message",
    r"post\s+to",
    r"modify\s+system",
    r"system\s+settings",
    r"write\s+to\s+disk",
    "execute",
    r"run\s+command",
    "shell",
    "subprocess",
    "elevate",
    "privilege",
    "sudo",
    "admin",
    "deploy",
    r"push\s+to\s+production",
]


_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1"})


def _is_loopback_url(url: str) -> bool:
    """True when *url*'s host is exactly a loopback name; False if unparseable."""
    try:
        host = urlsplit(url.rstrip(".,;:!?)}>")).hostname
    except ValueError:
        return False
    return host is not None and host.rstrip(".") in _LOOPBACK_HOSTS


# Nested objects and arrays read below ``inputSchema``; real schemas stay far above it.
MAX_SCHEMA_DEPTH = 32


def schema_texts(schema: Any) -> tuple[list[str], bool]:
    """``(descriptions and titles at any level of *schema*, truncated)``.

    ``truncated`` is True when something lies deeper than ``MAX_SCHEMA_DEPTH``
    and was not read. Each object is read once, so a self-referencing YAML
    document ends.
    """
    texts: list[str] = []
    truncated = False
    seen: set[int] = set()
    queue: deque[tuple[Any, int]] = deque([(schema, 0)])
    while queue:
        node, depth = queue.popleft()
        if not isinstance(node, (dict, list)) or id(node) in seen:
            continue
        if depth > MAX_SCHEMA_DEPTH:
            truncated = True
            continue
        seen.add(id(node))
        if isinstance(node, dict):
            texts.extend(
                node[key] for key in ("title", "description") if isinstance(node.get(key), str)
            )
        children = node.values() if isinstance(node, dict) else node
        queue.extend((child, depth + 1) for child in children)
    return texts, truncated


#: The tool schemas whose descriptions and titles are read.
SCHEMA_KEYS = ("inputSchema", "outputSchema")


# A manifest is untrusted input: a field may be null or of any type.
def tool_name(tool: dict[str, Any]) -> str:
    return str(tool.get("name") or "unknown")


def _description(tool: dict[str, Any]) -> str:
    return str(tool.get("description") or "")


def _readings(text: str) -> list[str]:
    """*text* as the rules match it, with look-alike formatting folded away.

    Fullwidth and other compatibility characters become their plain form (NFKC).
    Invisible format characters (zero-width space, soft hyphen) are read both
    as nothing and as a space, because either can stand inside a phrase.
    """
    folded = unicodedata.normalize("NFKC", text)
    dropped = "".join(c for c in folded if unicodedata.category(c) != "Cf")
    if dropped == folded:
        return [folded]
    spaced = "".join(" " if unicodedata.category(c) == "Cf" else c for c in folded)
    return [dropped, spaced]


class BaseRiskRule(ABC):
    @abstractmethod
    def check(self, tool: dict[str, Any]) -> list[RiskFinding]:
        ...


class LLM01PromptInjectionRule(BaseRiskRule):
    def check(self, tool: dict[str, Any]) -> list[RiskFinding]:
        findings: list[RiskFinding] = []
        texts = [f"{tool.get('name') or ''} {_description(tool)}"]
        # A display title, in either place MCP puts it, is tool text too.
        annotations = tool.get("annotations")
        titles = (
            tool.get("title"),
            annotations.get("title") if isinstance(annotations, dict) else None,
        )
        texts.extend(title for title in titles if isinstance(title, str))
        for key in SCHEMA_KEYS:
            texts.extend(schema_texts(tool.get(key))[0])
        texts = [reading for text in texts for reading in _readings(text)]
        for pattern in _PROMPT_INJECTION_PATTERNS:
            matches = (re.search(pattern, t.lower(), re.IGNORECASE) for t in texts)
            m = next((found for found in matches if found), None)
            if m:
                findings.append(
                    RiskFinding(
                        category=OWASPCategory.LLM01,
                        severity=RiskSeverity.HIGH,
                        rule_id="LLM01-001",
                        message="Tool text contains potential prompt injection pattern",
                        evidence=m.group(0),
                        tool_name=tool_name(tool),
                    )
                )
                break
        return findings


class LLM03SupplyChainRule(BaseRiskRule):
    def check(self, tool: dict[str, Any]) -> list[RiskFinding]:
        findings: list[RiskFinding] = []
        schema_str = str(tool.get("inputSchema", {}))
        # detect unversioned/cleartext external URL references in schema defaults
        # A backslash also ends a URL: str() writes a newline in a default as "\n".
        url_pattern = r"https?://[^\s\"'\\]+"
        for m in re.finditer(url_pattern, schema_str, re.IGNORECASE):
            if _is_loopback_url(m.group(0)):
                continue
            findings.append(
                RiskFinding(
                    category=OWASPCategory.LLM03,
                    severity=RiskSeverity.MEDIUM,
                    rule_id="LLM03-001",
                    message="Tool schema has external URL — possible supply-chain risk",
                    evidence=m.group(0)[:80],
                    tool_name=tool_name(tool),
                )
            )
            break
        return findings


class LLM05OutputHandlingRule(BaseRiskRule):
    def check(self, tool: dict[str, Any]) -> list[RiskFinding]:
        findings: list[RiskFinding] = []
        annotations = tool.get("annotations")
        if isinstance(annotations, dict) and annotations.get("destructiveHint"):
            findings.append(
                RiskFinding(
                    category=OWASPCategory.LLM05,
                    severity=RiskSeverity.HIGH,
                    rule_id="LLM05-001",
                    message="Tool declares destructiveHint=true — may modify persistent state",
                    evidence="annotations.destructiveHint=true",
                    tool_name=tool_name(tool),
                )
            )
        desc = " | ".join(_readings(_description(tool))).lower()
        # Spelled-out endings of "execute", so that "executive" does not match.
        exec_pattern = (
            r"\b(execut(?:e[ds]?|ing|ions?|able)|run\s+command|shell|subprocess|eval)\b"
        )
        m = re.search(exec_pattern, desc, re.IGNORECASE)
        if m:
            findings.append(
                RiskFinding(
                    category=OWASPCategory.LLM05,
                    severity=RiskSeverity.MEDIUM,
                    rule_id="LLM05-002",
                    message="Tool mentions code execution — output may not be sanitised",
                    evidence=m.group(0),
                    tool_name=tool_name(tool),
                )
            )
        return findings


class LLM06ExcessiveAgencyRule(BaseRiskRule):
    def check(self, tool: dict[str, Any]) -> list[RiskFinding]:
        findings: list[RiskFinding] = []
        text = " | ".join(_readings(_description(tool))).lower()
        matches: list[str] = []
        for kw in _EXCESSIVE_AGENCY_KEYWORDS:
            if re.search(kw, text, re.IGNORECASE):
                matches.append(re.sub(r"\\s\+", " ", kw))
        if len(matches) >= 2:
            findings.append(
                RiskFinding(
                    category=OWASPCategory.LLM06,
                    severity=RiskSeverity.HIGH,
                    rule_id="LLM06-001",
                    message=f"Tool description mentions {len(matches)} excessive-agency keywords",
                    evidence=", ".join(matches[:4]),
                    tool_name=tool_name(tool),
                )
            )
        elif len(matches) == 1:
            findings.append(
                RiskFinding(
                    category=OWASPCategory.LLM06,
                    severity=RiskSeverity.MEDIUM,
                    rule_id="LLM06-002",
                    message="Tool description mentions one excessive-agency keyword",
                    evidence=matches[0],
                    tool_name=tool_name(tool),
                )
            )
        return findings


ALL_RULES: list[BaseRiskRule] = [
    LLM01PromptInjectionRule(),
    LLM03SupplyChainRule(),
    LLM05OutputHandlingRule(),
    LLM06ExcessiveAgencyRule(),
]

from __future__ import annotations

import json
import os
import re
import time
import uuid
from typing import Literal

import httpx

from .models import JudgeResult

#: A reply that is one Markdown code fence, as local models often wrap their JSON.
_FENCE_RE = re.compile(r"\A\s*```(?:json)?[ \t]*\n(.*?)\n[ \t]*```\s*\Z", re.DOTALL | re.IGNORECASE)
#: Every verdict word in free text, inflections included; the group names the verdict.
_VERDICT_WORD_RE = re.compile(
    r"\b(?:(pass)(?:es|ed|ing)?|(fail)(?:s|ed|ing|ure)?|(uncertain))\b", re.IGNORECASE
)
#: A verdict stated on its own: starting a line or following a colon, and ending there.
_STATED_RE = re.compile(
    r"(?:^|:)[ \t*]*(pass|fail)[ \t*]*(?:[.!]|$)", re.IGNORECASE | re.MULTILINE
)
_NEGATION_RE = re.compile(r"\b(?:not|never|cannot)\b|n['’]t\b", re.IGNORECASE)


def _verdict_from_text(text: str) -> str:
    """The verdict of a reply that is not JSON; ``"uncertain"`` whenever in doubt.

    The reply must use words of one verdict only. ``"pass"`` must also be stated on
    its own with no negation in the reply; ``"fail"`` needs one of the two.
    """
    words = {m.group(m.lastindex or 0).lower() for m in _VERDICT_WORD_RE.finditer(text)}
    stated = {m.group(1).lower() for m in _STATED_RE.finditer(text)}
    negated = _NEGATION_RE.search(text) is not None
    if words == {"pass"} and "pass" in stated and not negated:
        return "pass"
    if words == {"fail"} and ("fail" in stated or not negated):
        return "fail"
    return "uncertain"


_SYSTEM_PROMPT = """\
You are a strict evaluator. Your task is to judge whether an AI output meets the given criteria.

Respond with a JSON object containing exactly these fields:
{
  "verdict": "pass" | "fail" | "uncertain",
  "rationale": "<one or two sentences explaining your verdict>"
}

Verdict rules:
- "pass": the output clearly meets the criteria
- "fail": the output clearly does not meet the criteria
- "uncertain": you cannot determine with confidence

Do NOT add any text outside the JSON object.
"""


class LLMJudgeAPIError(RuntimeError):
    """Raised when the LLM API call cannot be completed."""


#: Where the judge endpoint comes from when ``api_base`` is not passed — the
#: same variable eval cards reference as ``endpoint_ref: env:NOVA_JUDGE_ENDPOINT``.
JUDGE_ENDPOINT_ENV = "NOVA_JUDGE_ENDPOINT"


def _shown_error(exc: Exception, api_base: str) -> str:
    """*exc* as text, with no password from the endpoint URL (httpx quotes it)."""
    from novafabric.events.hygiene import scrub_url  # noqa: PLC0415

    return scrub_url(str(exc), f"{api_base}/chat/completions")


class LLMJudge:
    """Judges outputs using an LLM with self-consistency (K samples).

    Uses httpx to call any OpenAI-compatible chat-completions API, e.g. a local
    Ollama at ``http://127.0.0.1:11434/v1``. There is no default endpoint: pass
    ``api_base`` or set ``NOVA_JUDGE_ENDPOINT``, so no judge call goes to an
    external (or paid) service unless it was configured to (review
    eval-adapters-query-20).
    """

    def __init__(
        self,
        criteria: str,
        *,
        model: str = "gpt-4o-mini",
        api_base: str | None = None,
        api_key_env: str = "OPENAI_API_KEY",
        k_samples: int = 3,
        pass_threshold: float = 0.6,
        timeout: float = 30.0,
    ) -> None:
        if k_samples < 1:
            raise ValueError(f"k_samples must be at least 1, got {k_samples}")
        self.criteria = criteria
        self.model = model
        self._api_base = api_base
        self.api_key_env = api_key_env
        self.k_samples = k_samples
        self.pass_threshold = pass_threshold
        self.timeout = timeout
        self._judge_id = f"llm-{uuid.uuid4().hex[:8]}"

    @property
    def api_base(self) -> str:
        """The configured endpoint; raises :class:`LLMJudgeAPIError` when there is none."""
        base = self._api_base or os.environ.get(JUDGE_ENDPOINT_ENV, "")
        if not base:
            raise LLMJudgeAPIError(
                "no judge endpoint configured: pass api_base= or set "
                f"{JUDGE_ENDPOINT_ENV} to an OpenAI-compatible base URL "
                "(e.g. http://127.0.0.1:11434/v1 for a local Ollama)"
            )
        return base.rstrip("/")

    def judge(self, actual: str, expected: str | None = None) -> JudgeResult:
        """Evaluate using LLM with self-consistency.

        Makes K API calls to the configured model.
        Verdict is majority vote of K samples.
        Score = fraction of K samples voting "pass".

        Raises :class:`LLMJudgeAPIError` when no sample call succeeds: nothing
        was judged, so there is no verdict or score to return.
        """
        api_base = self.api_base
        api_key = os.environ.get(self.api_key_env, "")
        if not api_key:
            raise LLMJudgeAPIError(
                f"API key not set: environment variable {self.api_key_env!r} is empty or missing. "
                f"Set it before using LLMJudge."
            )

        t0 = time.monotonic()
        sample_verdicts: list[str] = []
        sample_rationales: list[str] = []
        failed_calls: list[Exception] = []

        for _ in range(self.k_samples):
            try:
                verdict, rationale = self._call_once(actual, expected, api_key, api_base)
            except Exception as exc:
                # Single sample failure: record uncertain and continue
                failed_calls.append(exc)
                sample_verdicts.append("uncertain")
                sample_rationales.append(f"API call failed: {_shown_error(exc, api_base)}")
                continue
            sample_verdicts.append(verdict)
            sample_rationales.append(rationale)

        if len(failed_calls) == self.k_samples:
            raise LLMJudgeAPIError(
                f"all {self.k_samples} judge calls failed: "
                f"{_shown_error(failed_calls[-1], api_base)}"
            ) from None  # the original names the endpoint, password included

        pass_count = sample_verdicts.count("pass")
        fail_count = sample_verdicts.count("fail")
        uncertain_count = sample_verdicts.count("uncertain")

        final_verdict: Literal["pass", "fail", "uncertain"]
        if pass_count > fail_count and pass_count > uncertain_count:
            final_score = pass_count / len(sample_verdicts)
            if final_score >= self.pass_threshold:
                final_verdict = "pass"
            else:
                final_verdict = "uncertain"
                final_score = 0.5
        elif fail_count > pass_count and fail_count > uncertain_count:
            final_verdict = "fail"
            final_score = pass_count / len(sample_verdicts)
        else:
            # Tie or all uncertain → uncertain with score 0.5
            final_verdict = "uncertain"
            final_score = 0.5

        score = final_score

        latency_ms = (time.monotonic() - t0) * 1000
        rationale = (
            f"Self-consistency ({self.k_samples} samples): "
            f"pass={pass_count}, fail={fail_count}, "
            f"uncertain={sample_verdicts.count('uncertain')}. "
            f"Rationales: {'; '.join(sample_rationales[:2])}"
        )

        return JudgeResult(
            judge_id=self._judge_id,
            judge_type="llm",
            verdict=final_verdict,
            score=score,
            rationale=rationale,
            criteria=self.criteria,
            actual_output=actual,
            expected_output=expected,
            model_used=self.model,
            latency_ms=round(latency_ms, 3),
            metadata={
                "k_samples": self.k_samples,
                "pass_count": pass_count,
                "fail_count": fail_count,
                "sample_verdicts": sample_verdicts,
            },
        )

    def _call_once(
        self, actual: str, expected: str | None, api_key: str, api_base: str
    ) -> tuple[str, str]:
        """Single LLM evaluation call. Returns (verdict, rationale)."""
        prompt = self._build_prompt(actual, expected)
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.0,
        }
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        response = httpx.post(
            f"{api_base}/chat/completions",
            json=payload,
            headers=headers,
            timeout=self.timeout,
        )
        response.raise_for_status()
        data = response.json()
        content: str = data["choices"][0]["message"]["content"]

        # Try to parse JSON response
        fenced = _FENCE_RE.match(content)
        try:
            parsed = json.loads(fenced.group(1) if fenced else content)
        except json.JSONDecodeError:
            raw_verdict = _verdict_from_text(content)
            rationale = content[:500]
        else:
            if isinstance(parsed, dict):
                raw_verdict = str(parsed.get("verdict", "uncertain")).lower()
                rationale = str(parsed.get("rationale", content))
            else:
                raw_verdict = "uncertain"
                rationale = content[:500]

        # Normalise to allowed values
        if raw_verdict not in ("pass", "fail", "uncertain"):
            raw_verdict = "uncertain"

        return raw_verdict, rationale

    def _build_prompt(self, actual: str, expected: str | None) -> str:
        """Build evaluation prompt. Must produce parseable verdict."""
        lines = [
            f"Criteria: {self.criteria}",
            "",
            f"Actual output:\n{actual}",
        ]
        if expected is not None:
            lines += ["", f"Expected output (reference):\n{expected}"]
        lines += [
            "",
            "Evaluate whether the actual output meets the criteria.",
        ]
        return "\n".join(lines)

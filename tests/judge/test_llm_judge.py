from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from novafabric.judge._llm_judge import LLMJudge, LLMJudgeAPIError
from novafabric.judge.models import JudgeResult


def _mock_response(verdict: str, rationale: str = "test rationale") -> MagicMock:
    """Build a mock httpx.Response that returns a chat-completions JSON body."""
    payload = {
        "choices": [
            {
                "message": {
                    "content": json.dumps({"verdict": verdict, "rationale": rationale})
                }
            }
        ]
    }
    mock_resp = MagicMock()
    mock_resp.json.return_value = payload
    mock_resp.raise_for_status.return_value = None
    return mock_resp


@pytest.fixture(autouse=True)
def _judge_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    """A local OpenAI-compatible endpoint; nothing here reaches a network."""
    monkeypatch.setenv("NOVA_JUDGE_ENDPOINT", "http://127.0.0.1:11434/v1")


class TestLLMJudgeEndpoint:
    """Review eval-adapters-query-20: the default was https://api.openai.com/v1 — a
    hardcoded external, paid service."""

    def test_no_endpoint_configured_is_refused_before_any_call(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("NOVA_JUDGE_ENDPOINT")
        monkeypatch.setenv("OPENAI_API_KEY", "k")
        with patch("httpx.post") as post, pytest.raises(LLMJudgeAPIError, match="NOVA_JUDGE_ENDPOINT"):
            LLMJudge("criteria").judge("output")
        post.assert_not_called()

    def test_the_endpoint_comes_from_the_environment(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "k")
        with patch("httpx.post", return_value=_mock_response("pass")) as post:
            LLMJudge("criteria", k_samples=1).judge("output")
        assert post.call_args.args[0].startswith("http://127.0.0.1:11434/v1/")

    def test_an_explicit_api_base_wins(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "k")
        with patch("httpx.post", return_value=_mock_response("pass")) as post:
            LLMJudge("criteria", k_samples=1, api_base="http://judge.internal/v1/").judge("o")
        assert post.call_args.args[0].startswith("http://judge.internal/v1/")


class TestLLMJudgeAPIKeyCheck:
    def test_api_key_not_set_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Missing API key env var raises LLMJudgeAPIError before any HTTP call."""
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.setenv("TEST_KEY_MISSING", "")
        judge = LLMJudge("criteria", api_key_env="TEST_KEY_MISSING")
        with pytest.raises(LLMJudgeAPIError, match="API key not set"):
            judge.judge("actual output")

    def test_api_key_env_missing_entirely(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Env var not present at all → LLMJudgeAPIError."""
        monkeypatch.delenv("SOME_NONEXISTENT_KEY_XYZ", raising=False)
        judge = LLMJudge("criteria", api_key_env="SOME_NONEXISTENT_KEY_XYZ")
        with pytest.raises(LLMJudgeAPIError):
            judge.judge("actual output")


class TestLLMJudgeAPIFailure:
    def test_all_calls_failing_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """When ALL API calls fail, nothing was judged: no verdict and no score."""
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        judge = LLMJudge("criteria", k_samples=2)

        with patch(
            "novafabric.judge._llm_judge.httpx.post",
            side_effect=Exception("connection refused"),
        ), pytest.raises(LLMJudgeAPIError, match="all 2 judge calls failed"):
            judge.judge("actual output")

    def test_one_failed_call_is_recorded_as_uncertain(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        judge = LLMJudge("criteria", k_samples=3)

        with patch(
            "novafabric.judge._llm_judge.httpx.post",
            side_effect=[Exception("reset"), _mock_response("pass"), _mock_response("pass")],
        ):
            result = judge.judge("actual output")

        assert result.verdict == "pass"
        assert result.metadata["sample_verdicts"] == ["uncertain", "pass", "pass"]
        assert "API call failed" in result.rationale

    @pytest.mark.parametrize("k_samples", [0, -1])
    def test_k_samples_below_one_is_refused(self, k_samples: int) -> None:
        with pytest.raises(ValueError, match="k_samples"):
            LLMJudge("criteria", k_samples=k_samples)

    def test_http_error_response_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """HTTP 4xx/5xx on the only sample raises."""
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        judge = LLMJudge("criteria", k_samples=1)

        mock_resp = MagicMock()
        import httpx
        mock_resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            "403 Forbidden", request=MagicMock(), response=MagicMock()
        )

        with patch(
            "novafabric.judge._llm_judge.httpx.post", return_value=mock_resp
        ), pytest.raises(LLMJudgeAPIError, match="403 Forbidden"):
            judge.judge("actual output")


class TestLLMJudgeMajorityVote:
    def test_majority_vote_k3_two_pass_one_fail(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """2 pass + 1 fail → final verdict pass, score = 2/3."""
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        judge = LLMJudge("criteria", k_samples=3)

        responses = [
            _mock_response("pass"),
            _mock_response("pass"),
            _mock_response("fail"),
        ]

        with patch("novafabric.judge._llm_judge.httpx.post", side_effect=responses):
            result = judge.judge("actual output")

        assert result.verdict == "pass"
        assert result.score == pytest.approx(2 / 3)
        assert isinstance(result, JudgeResult)

    def test_majority_vote_all_fail(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """All K samples vote fail → final verdict fail, score = 0.0."""
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        judge = LLMJudge("criteria", k_samples=3)

        responses = [
            _mock_response("fail"),
            _mock_response("fail"),
            _mock_response("fail"),
        ]

        with patch("novafabric.judge._llm_judge.httpx.post", side_effect=responses):
            result = judge.judge("actual output")

        assert result.verdict == "fail"
        assert result.score == pytest.approx(0.0)

    def test_majority_vote_all_pass(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """All K samples vote pass → final verdict pass, score = 1.0."""
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        judge = LLMJudge("criteria", k_samples=3)

        responses = [
            _mock_response("pass"),
            _mock_response("pass"),
            _mock_response("pass"),
        ]

        with patch("novafabric.judge._llm_judge.httpx.post", side_effect=responses):
            result = judge.judge("actual output")

        assert result.verdict == "pass"
        assert result.score == pytest.approx(1.0)

    def test_judge_result_metadata(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """JudgeResult has model_used and k_samples in metadata."""
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        judge = LLMJudge("criteria", k_samples=2, model="gpt-4o-mini")

        responses = [_mock_response("pass"), _mock_response("pass")]

        with patch("novafabric.judge._llm_judge.httpx.post", side_effect=responses):
            result = judge.judge("output")

        assert result.model_used == "gpt-4o-mini"
        assert result.metadata["k_samples"] == 2
        assert result.judge_type == "llm"

    def test_fallback_regex_parsing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """If LLM returns non-JSON text, regex fallback extracts verdict."""
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        judge = LLMJudge("criteria", k_samples=1)

        # Return non-JSON content
        payload = {
            "choices": [{"message": {"content": "After evaluation: PASS. Looks good."}}]
        }
        mock_resp = MagicMock()
        mock_resp.json.return_value = payload
        mock_resp.raise_for_status.return_value = None

        with patch("novafabric.judge._llm_judge.httpx.post", return_value=mock_resp):
            result = judge.judge("output")

        assert result.verdict == "pass"

    @pytest.mark.parametrize(
        ("content", "verdict"),
        [
            ("PASS", "pass"),
            ("**Verdict:** pass.", "pass"),
            ("Verdict: **PASS**", "pass"),
            ("This output does not pass the criteria. Verdict: FAIL", "uncertain"),
            ("The output does not PASS.", "uncertain"),
            ("I cannot tell whether this should PASS", "uncertain"),
            ("It passes some checks. Verdict: FAIL", "uncertain"),
            ("It doesn't meet the bar.\nPASS", "uncertain"),
            ("It does not fail.", "uncertain"),
            ("The output does not meet the criteria.\nFAIL", "fail"),
            ("This output fails the criteria.", "fail"),
            ('"PASS"', "uncertain"),
            ('```json\n{"rationale": "does not pass", "verdict": "fail"}\n```', "fail"),
            ('```\n{"verdict": "pass", "rationale": "no failure found"}\n```', "pass"),
        ],
    )
    def test_a_reply_that_is_not_plain_json_never_passes_in_doubt(
        self, monkeypatch: pytest.MonkeyPatch, content: str, verdict: str
    ) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"choices": [{"message": {"content": content}}]}

        with patch("novafabric.judge._llm_judge.httpx.post", return_value=mock_resp):
            result = LLMJudge("criteria", k_samples=1).judge("output")

        assert result.verdict == verdict

    def test_expected_output_included_in_prompt(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """When expected output is provided, prompt includes the reference."""
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        judge = LLMJudge("criteria", k_samples=1)
        prompt = judge._build_prompt("actual", "expected")
        assert "expected" in prompt.lower()
        assert "actual" in prompt.lower()

"""An exception whose ``__str__`` raises, on the capture paths outside the SDK hooks."""

from __future__ import annotations

import types
from typing import Any

import pytest

from novafabric.adapters import langgraph, mlflow
from novafabric.capture import _tool_codec as codec
from novafabric.capture.hooks._bedrock import BodySink
from novafabric.capture.hooks._urllib3 import Urllib3Hook

SPAN = "0123456789abcdef"
AT = "2026-01-01T00:00:00.000000Z"
PLACEHOLDER = "(unprintable Unprintable)"
URL = "https://bedrock-runtime.us-east-1.amazonaws.com/model/m/converse"


class Unprintable(Exception):
    def __str__(self) -> str:
        raise RuntimeError("str broke")


ERRORS = [(Unprintable(), PLACEHOLDER), (ValueError("boom"), "boom")]


class _ListWriter:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    def append_model_call(self, rec: dict[str, Any]) -> None:
        self.records.append(rec)


@pytest.mark.parametrize(("error", "message"), ERRORS)
@pytest.mark.parametrize("where", ["raised", "read_error"])
def test_bedrock_over_urllib3_records_the_error(
    where: str, error: Exception, message: str
) -> None:
    writer = _ListWriter()
    hook = Urllib3Hook(writer, SPAN)  # type: ignore[arg-type]
    kwargs: dict[str, Any] = {where: error}
    if where == "read_error":
        kwargs["sink"] = BodySink("aws.bedrock.converse", 200, None)
    hook._write_bedrock(
        "aws.bedrock.converse", URL, {}, 0 if where == "raised" else 200, AT, 1, **kwargs
    )

    (rec,) = writer.records
    assert rec["status"] == "error"
    assert rec["error"]["message"] == message


@pytest.mark.parametrize(("error", "message"), ERRORS)
def test_langgraph_run_records_the_error(
    error: Exception, message: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    run = types.SimpleNamespace(writer=None, exit_code=0, error=None)

    langgraph._GraphRun.fail(run, error)  # type: ignore[arg-type]

    assert run.exit_code == 1
    assert run.error["message"] == message


def test_mlflow_lookup_classifies_an_unprintable_error() -> None:
    assert mlflow._classify(Unprintable()) == "unavailable"


@pytest.mark.parametrize(("error", "message"), ERRORS)
def test_tool_argument_whose_dump_raises_is_refused(error: Exception, message: str) -> None:
    class Model:
        def model_dump(self, mode: str) -> Any:
            raise error

    with pytest.raises(codec.NotJSONRepresentable) as caught:
        codec._argument_value(Model(), "argument `a`")

    assert caught.value.why == f"could not be dumped ({type(error).__name__})"
    assert message not in caught.value.why

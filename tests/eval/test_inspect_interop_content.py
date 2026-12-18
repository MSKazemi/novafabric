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

"""The Inspect JSON import keeps credentials and free text out of the capsule record.

The logs below follow the shape Inspect itself writes (an ``EvalSpec`` header with
``task_args``/``model_args``/``model_generate_config``, samples with ``error`` carrying
``traceback_ansi``, ``files`` and ``setup``). Every credential is built at run time so no
literal secret sits in the source.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.eval.inspect_interop import (
    IMPORT_RECORD_PATH,
    SUPPORTED_LOG_VERSIONS,
    import_inspect_data,
    import_inspect_log,
)
from novafabric.eval.scores import SCORES_FILENAME

runner = CliRunner()

_ESC = "\x1b"
_TOKEN = "ghp_" + "a1B2c3D4e5F6g7H8i9J0" * 2  # 4 + 40 characters, GitHub shape
_PROMPT = "Summarise the patient record for Jane Q. Example"
_COMPLETION = "The patient was admitted on the third of May"


def _colour(text: str) -> str:
    return f"{_ESC}[31m{text}{_ESC}[0m"


def _real_shape_log() -> dict[str, Any]:
    error_text = f"AuthenticationError: bad key {_TOKEN} while sending {_PROMPT!r}"
    return {
        "version": SUPPORTED_LOG_VERSIONS[-1],
        "status": "success",
        "eval": {
            "eval_id": "3xU6nQkQmZ2c8W8Z7p5aFh",
            "run_id": "cSNvBpqsDsRFCsSLLh9oPK",
            "created": "2026-07-01T12:00:00+00:00",
            "task": "example/hello",
            "task_id": "kDzUJTAyLCyxYwaEZAdT26",
            "task_version": 0,
            "task_file": "evals/hello.py",
            "task_args": {"system_prompt": _PROMPT},
            "task_args_passed": {"system_prompt": _PROMPT},
            "solver": "generate",
            "solver_args": {"template": _PROMPT},
            "model": "openai/gpt-4o",
            "model_base_url": f"https://user:{'pw' * 8}@models.example.invalid/v1",
            "model_args": {"api_key": _TOKEN},
            "model_generate_config": {"system_message": _PROMPT},
            "metadata": {"note": _PROMPT},
            "scorers": [{"name": "match", "options": {}, "metadata": {}}],
            "dataset": {"name": "hello-dataset", "samples": 1},
            "revision": {"type": "git", "commit": "a1b2c3d"},
            "packages": {"inspect_ai": "0.3.46"},
            "config": {"epochs": 1},
        },
        "results": {"total_samples": 1, "completed_samples": 1, "scores": []},
        "samples": [
            {
                "id": 1,
                "epoch": 1,
                "input": _PROMPT,
                "target": "n/a",
                "output": {"completion": _COMPLETION},
                "files": {"data.txt": _COMPLETION},
                "setup": f"echo {_PROMPT}",
                "sandbox": {"type": "docker", "config": _PROMPT},
                "error": {
                    "message": error_text,
                    "traceback": error_text,
                    "traceback_ansi": _colour("AuthenticationError") + f": bad key {_TOKEN}"
                    + _colour(f" while sending {_PROMPT!r}"),
                },
                "error_retries": [{"message": _COMPLETION}],
                "uuid": "Kk3mYfJ4hXq6wP9sA2dVbE",
                "total_time": 1.5,
                "model_usage": {"openai/gpt-4o": {"input_tokens": 3, "output_tokens": 4}},
                "scores": {"match": {"value": "C", "answer": _COMPLETION}},
            }
        ],
    }


def _record_text(result: Any) -> str:
    return json.dumps(result.model_dump(), ensure_ascii=False)


def test_credentials_in_error_traceback_never_reach_the_record() -> None:
    result = import_inspect_data(_real_shape_log(), "log")
    text = _record_text(result)
    assert _TOKEN not in text
    assert _TOKEN[4:] not in text


def test_free_text_blocks_are_named_not_copied() -> None:
    result = import_inspect_data(_real_shape_log(), "log")
    text = _record_text(result)
    assert _PROMPT not in text
    assert _COMPLETION not in text
    for name in (
        "eval.task_args",
        "eval.task_args_passed",
        "eval.solver_args",
        "eval.model_args",
        "eval.model_generate_config",
        "eval.metadata",
        "eval.scorers",
        "samples[0].error",
        "samples[0].error_retries",
        "samples[0].files",
        "samples[0].sandbox",
    ):
        assert name in result.omitted, name
        assert name not in result.unmapped, name
    # A scalar script is free text too.
    assert "samples[0].setup" in result.omitted
    assert "samples[0].setup" not in result.unmapped


def test_identifying_and_accounting_fields_are_still_preserved() -> None:
    result = import_inspect_data(_real_shape_log(), "log")
    assert result.unmapped["eval.task_version"] == 0
    assert result.unmapped["eval.revision"] == {"type": "git", "commit": "a1b2c3d"}
    assert result.unmapped["eval.packages"] == {"inspect_ai": "0.3.46"}
    assert result.unmapped["eval.config"] == {"epochs": 1}
    assert result.unmapped["samples[0].uuid"] == "Kk3mYfJ4hXq6wP9sA2dVbE"
    assert result.unmapped["samples[0].total_time"] == 1.5
    assert result.unmapped["samples[0].model_usage"] == {
        "openai/gpt-4o": {"input_tokens": 3, "output_tokens": 4}
    }
    assert len(result.scores) == 1


def test_a_sample_that_errored_is_still_visible_as_errored() -> None:
    result = import_inspect_data(_real_shape_log(), "log")
    assert result.unmapped["samples[0].errored"] is True


def test_url_password_in_a_kept_scalar_is_masked() -> None:
    result = import_inspect_data(_real_shape_log(), "log")
    url = result.unmapped["eval.model_base_url"]
    assert "pw" * 8 not in url
    assert "models.example.invalid" in url


def test_secret_in_a_short_categorical_score_value_is_masked() -> None:
    log = _real_shape_log()
    log["samples"][0]["scores"] = {"match": {"value": _TOKEN}}
    result = import_inspect_data(log, "log")
    assert _TOKEN not in _record_text(result)
    assert len(result.scores) == 1
    assert _TOKEN not in str(result.scores[0].value)


def test_secret_in_a_scorer_name_and_in_a_structured_value_is_masked() -> None:
    log = _real_shape_log()
    log["samples"][0]["scores"] = {
        "match": {"value": {"verdict": _colour(_TOKEN)}},
        _TOKEN: {"value": 1},
    }
    result = import_inspect_data(log, "log")
    assert _TOKEN not in _record_text(result)
    assert all(_TOKEN not in s.name and _TOKEN not in s.evaluator_id for s in result.scores)


def test_long_text_score_value_is_not_a_score_and_is_named() -> None:
    log = _real_shape_log()
    log["samples"][0]["scores"] = {"judge": {"value": _COMPLETION * 20}}
    result = import_inspect_data(log, "log")
    assert result.scores == []
    assert "samples[0].scores.judge.value" in result.omitted
    assert _COMPLETION not in _record_text(result)


def test_non_dict_sample_with_a_secret_is_masked() -> None:
    log = _real_shape_log()
    log["samples"] = [f"oops {_TOKEN}"]
    result = import_inspect_data(log, "log")
    assert _TOKEN not in _record_text(result)
    assert "samples[0]" in result.unmapped


def test_cli_import_writes_no_credential_or_free_text(tmp_path: Path) -> None:
    src = tmp_path / "real.json"
    src.write_text(json.dumps(_real_shape_log()), encoding="utf-8")
    cap = tmp_path / "capsule"
    out = runner.invoke(app, ["eval", "import-inspect", str(src), "--capsule", str(cap)])
    assert out.exit_code == 0, out.output
    for path in (cap / IMPORT_RECORD_PATH, cap / SCORES_FILENAME):
        text = path.read_text(encoding="utf-8")
        assert _TOKEN not in text, path.name
        assert _PROMPT not in text, path.name
        assert _COMPLETION not in text, path.name
    assert import_inspect_log(src).omitted  # the file path form agrees with the data form

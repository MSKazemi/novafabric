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

"""A score whose text cannot be written as UTF-8 is refused before the append.

JSON can spell a lone surrogate, and an unconstrained ``str`` field keeps it. The
failure then came from the append, as an exception no caller expects.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from novafabric.eval.score_submission import (
    ScoreSubmissionRequest,
    SubmissionInvalidError,
    submit_request,
)
from novafabric.eval.scores import SCORES_FILENAME, read_scores

_SPAN = "sha256:" + "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"


def _submit(tmp_path: Path, **over: Any) -> Path:
    cap = tmp_path / "capsule"
    cap.mkdir()
    (cap / "capsule.yaml").write_text("run_id: 01HXAY7M5JZ8R7K4P9DPBYK2WX\n")
    (cap / "trace.jsonl").write_text(json.dumps({"span_digest": _SPAN}) + "\n")
    body: dict[str, Any] = {
        "name": "tone",
        "value": "kind",
        "value_type": "categorical",
        "source": "judge",
        "evaluator_id": "ci://acme/repo#judge@v3",
        "subject": _SPAN,
        "eval_card_digest": _SPAN,
        **over,
    }
    try:
        submit_request(
            cap, ScoreSubmissionRequest.model_validate(body), db_path=tmp_path / "registry.db"
        )
    finally:
        assert (cap / SCORES_FILENAME).exists() is not any("\ud800" in str(v) for v in over.values())
    return cap


@pytest.mark.parametrize("field", ["value", "created_at"])
def test_a_lone_surrogate_is_refused_and_nothing_is_written(tmp_path: Path, field: str) -> None:
    with pytest.raises(SubmissionInvalidError, match="surrogates not allowed"):
        _submit(tmp_path, **{field: "x\ud800"})


def test_text_outside_ascii_is_stored(tmp_path: Path) -> None:
    cap = _submit(tmp_path, value="gentile è 😀")
    assert [s.value for s in read_scores(cap / SCORES_FILENAME)] == ["gentile è 😀"]

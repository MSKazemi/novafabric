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

"""A correction must correct the record it names (ADR-0119 rule 5).

Every reader that aggregates or gates reads :func:`effective_scores`, which drops
the record a correction supersedes. A "correction" under another metric name or
on another subject was accepted, so it silently removed the original score from
``nova diff --significance``, ``nova experiment compare`` and the registry gate
while adding a score somewhere else.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from novafabric.eval.score_submission import SupersedesNotFoundError, submit
from novafabric.eval.scores import (
    SCORES_FILENAME,
    boolean_metric_outcomes,
    effective_scores,
    read_scores,
)

_SPAN_A = "sha256:" + "a1" * 32
_SPAN_B = "sha256:" + "b2" * 32
_CARD = "sha256:" + "60303ae22b998861bce3b28f33eec1be758a213c86c93c076dbe9f558c11c752"


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "registry.db"


@pytest.fixture()
def capsule(tmp_path: Path) -> Path:
    """A capsule anchoring two span digests in its evidence stream."""
    cap = tmp_path / "capsule"
    cap.mkdir()
    (cap / "capsule.yaml").write_text("run_id: 01HXAY7M5JZ8R7K4P9DPBYK2WX\n")
    (cap / "trace.jsonl").write_text(
        json.dumps({"span_id": "a", "span_digest": _SPAN_A})
        + "\n"
        + json.dumps({"span_id": "b", "span_digest": _SPAN_B})
        + "\n"
    )
    return cap


def _submit(capsule: Path, db_path: Path, **over: object):
    kwargs: dict[str, object] = {
        "name": "exact_match",
        "value": False,
        "value_type": "boolean",
        "evaluator_id": "ci://acme/repo#exact@v1",
        "subject": _SPAN_A,
        "source": "code",
        "eval_card_digest": _CARD,
        "db_path": db_path,
    }
    kwargs.update(over)
    return submit(capsule, **kwargs)  # type: ignore[arg-type]


def test_correction_of_same_name_and_subject_is_accepted(capsule: Path, db_path: Path) -> None:
    first = _submit(capsule, db_path)
    fix = _submit(capsule, db_path, value=True, supersedes=first.score.score_id)
    scores = read_scores(capsule / SCORES_FILENAME)
    assert [s.score_id for s in scores] == [first.score.score_id, fix.score.score_id]
    assert boolean_metric_outcomes(scores, "exact_match") == [1]


def test_correction_under_another_name_is_refused(capsule: Path, db_path: Path) -> None:
    first = _submit(capsule, db_path)
    before = (capsule / SCORES_FILENAME).read_bytes()
    with pytest.raises(SupersedesNotFoundError, match="must keep the name and subject"):
        _submit(capsule, db_path, name="exact_matc", value=True, supersedes=first.score.score_id)
    # Nothing written: the failing exact_match score still counts.
    assert (capsule / SCORES_FILENAME).read_bytes() == before
    scores = read_scores(capsule / SCORES_FILENAME)
    assert boolean_metric_outcomes(scores, "exact_match") == [0]


def test_correction_on_another_subject_is_refused(capsule: Path, db_path: Path) -> None:
    first = _submit(capsule, db_path)
    before = (capsule / SCORES_FILENAME).read_bytes()
    with pytest.raises(SupersedesNotFoundError, match="must keep the name and subject"):
        _submit(capsule, db_path, subject=_SPAN_B, value=True, supersedes=first.score.score_id)
    assert (capsule / SCORES_FILENAME).read_bytes() == before
    effective = effective_scores(read_scores(capsule / SCORES_FILENAME))
    assert [(s.subject, s.value) for s in effective] == [(_SPAN_A, False)]


def test_chain_must_keep_the_target_through_every_link(capsule: Path, db_path: Path) -> None:
    a = _submit(capsule, db_path)
    b = _submit(capsule, db_path, value=True, supersedes=a.score.score_id)
    with pytest.raises(SupersedesNotFoundError):
        _submit(capsule, db_path, name="other", value=False, supersedes=b.score.score_id)
    c = _submit(capsule, db_path, value=False, supersedes=b.score.score_id)
    effective = effective_scores(read_scores(capsule / SCORES_FILENAME))
    assert [s.score_id for s in effective] == [c.score.score_id]


def test_missing_target_still_reports_not_present(capsule: Path, db_path: Path) -> None:
    _submit(capsule, db_path)
    with pytest.raises(SupersedesNotFoundError, match="not present"):
        _submit(capsule, db_path, supersedes="01HXAY7M5JZ8R7K4P9DPBYK2WX")

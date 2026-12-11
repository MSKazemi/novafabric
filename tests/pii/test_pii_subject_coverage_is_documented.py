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
"""What ``nova capture --pii-subject`` leaves in plaintext is what the docs list.

docs/cli-reference.md said "every literal occurrence of ``ID``" and "phone" and
"person name" with no limits. The stage never searches an id shorter than
``_MIN_LITERAL_SUBJECT``, matches case-sensitively, walks only string values of
the structured streams, and the cap-001 detector knows one phone format and one
name shape. Each gap is pinned here to the code *and* to the documented text,
with a positive control so no assertion holds vacuously: when the code closes a
gap, its test fails and the doc sentence has to go.
"""

from __future__ import annotations

from pathlib import Path

from novafabric.compliance.pii.detector import RegexDetector
from novafabric.pii import capture_stage
from novafabric.pii.capture_stage import SubjectEnvelopeStage
from novafabric.pii.dek import DEKStore
from novafabric.pii.envelope import TOKEN_RE

REPO = Path(__file__).resolve().parents[2]
PEPPER = b"coverage-pepper"
RUN = "run-coverage"


def _pii_subject_bullet() -> str:
    text = (REPO / "docs" / "cli-reference.md").read_text(encoding="utf-8")
    bullets = [line for line in text.splitlines() if line.startswith("- `--pii-subject ID`")]
    assert len(bullets) == 1, "expected exactly one --pii-subject option bullet"
    return bullets[0]


def _protect(tmp_path: Path, subject: str, obj: dict[str, object]) -> dict[str, object]:
    stage = SubjectEnvelopeStage(
        subject, pepper=PEPPER, dek_store_factory=lambda: DEKStore(tmp_path / "dek.db")
    )
    out, _findings, errors = stage.mask_mapping(obj, "capsule.yaml", "capsule-yaml", RUN)
    assert errors == []
    return out


def test_short_subject_id_is_not_searched_and_the_doc_says_so(tmp_path: Path) -> None:
    assert capture_stage._MIN_LITERAL_SUBJECT == 4
    short = _protect(tmp_path / "a", "bob", {"a": "ticket for bob today"})
    assert short["a"] == "ticket for bob today"
    # Control: the same sentence with a 4-character id is protected.
    long_ = _protect(tmp_path / "b", "bobx", {"a": "ticket for bobx today"})
    assert "bobx" not in str(long_["a"]) and TOKEN_RE.search(str(long_["a"]))
    assert "shorter than 4 characters" in _pii_subject_bullet()


def test_literal_match_is_case_sensitive_and_the_doc_says_so(tmp_path: Path) -> None:
    out = _protect(tmp_path, "patient-0042", {"a": "PATIENT-0042 admitted"})
    assert out["a"] == "PATIENT-0042 admitted"
    assert "case-sensitive" in _pii_subject_bullet()


def test_keys_and_non_string_values_stay_and_the_doc_says_so(tmp_path: Path) -> None:
    subject = "4242"
    out = _protect(tmp_path, subject, {subject: "x", "n": 4242, "s": "id 4242 here"})
    assert subject in out  # the key is unchanged
    assert out["n"] == 4242  # a number is never walked
    # Control: the string value is protected. The token's random hex digits may
    # contain "4242" by chance, so look for the subject outside the token only.
    assert TOKEN_RE.search(str(out["s"]))
    assert "4242" not in TOKEN_RE.sub("", str(out["s"]))
    bullet = _pii_subject_bullet()
    assert "object keys and non-string values" in bullet
    assert "file and directory names" in bullet


def test_detector_limits_match_the_doc() -> None:
    detector = RegexDetector()
    kinds = {s.entity_type for s in detector.detect("call 555-123-4567, Ada Lovelace")}
    assert kinds == {"PHONE", "PERSON"}  # controls: the shapes it does know
    assert detector.detect("call +44 20 7946 0958") == []
    assert [s for s in detector.detect("José García") if s.entity_type == "PERSON"] == []
    assert [s for s in detector.detect("Li Na") if s.entity_type == "PERSON"] == []
    bullet = _pii_subject_bullet()
    for example in ("+44 20 7946 0958", "José García", "Li Na", "3-3-4-digit"):
        assert example in bullet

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

"""CLI tests for ``nova eval import-inspect`` / ``export-inspect`` (NF-024)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from _sealed_capsule import nothing_added, seal_home, sealed_capsule, tree, verifies
from click.testing import Result
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.eval.inspect_interop import IMPORT_RECORD_PATH
from novafabric.eval.score_store import capsule_scores
from novafabric.eval.scores import SCORES_FILENAME, read_scores

runner = CliRunner()

FIXTURES = Path(__file__).parent.parent / "fixtures"
VALID_LOG = FIXTURES / "inspect_log_valid.json"
INVALID_LOG = FIXTURES / "inspect_log_invalid.json"


def test_import_inspect_help() -> None:
    result = runner.invoke(app, ["eval", "import-inspect", "--help"])
    assert result.exit_code == 0, result.output
    assert "Inspect" in result.output


def test_export_inspect_help() -> None:
    result = runner.invoke(app, ["eval", "export-inspect", "--help"])
    assert result.exit_code == 0, result.output
    assert "Inspect" in result.output


def test_import_inspect_writes_scores_record_and_facet(tmp_path: Path) -> None:
    cap = tmp_path / "capsule"
    result = runner.invoke(
        app, ["eval", "import-inspect", str(VALID_LOG), "--capsule", str(cap)]
    )
    assert result.exit_code == 0, result.output
    assert "Imported" in result.output
    assert "unmapped" in result.output
    scores = read_scores(cap / SCORES_FILENAME)
    assert len(scores) == 7  # 4 sample scores + 3 aggregate metrics
    # honesty ledger preserved under extensions/org.inspect/
    record = json.loads((cap / IMPORT_RECORD_PATH).read_text())
    assert record["provenance"]["source"] == "inspect-ai"
    assert record["unmapped"]
    assert record["omitted"]
    # NF-028 dataset facet recorded (no hashes in Inspect logs → unknown)
    facets = list((cap / "extensions" / "dev.novafabric.dataset-provenance").glob("*.json"))
    assert len(facets) == 1
    assert json.loads(facets[0].read_text())["name"] == "hello-dataset"


_FACET = "extensions/dev.novafabric.dataset-provenance/hello-dataset.json"


def _import(capsule: Path) -> Result:
    return runner.invoke(
        app, ["eval", "import-inspect", str(VALID_LOG), "--capsule", str(capsule)]
    )


@pytest.mark.parametrize("held", [None, IMPORT_RECORD_PATH, _FACET])
def test_import_inspect_adds_nothing_to_a_sealed_capsule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held: str | None
) -> None:
    seal_home(tmp_path / "nfhome", monkeypatch)
    cap = sealed_capsule(tmp_path / "capsule", {str(held): ""} if held else None)
    before = tree(cap)
    result = _import(cap)
    assert result.exit_code == 0, result.output
    assert "not written" in result.output
    assert tree(cap) == before
    assert len(capsule_scores(cap)) == 7  # a sealed capsule's scores are stored
    assert nothing_added(cap)


def test_import_inspect_refuses_a_directory_inside_a_sealed_capsule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seal_home(tmp_path / "nfhome", monkeypatch)
    cap = sealed_capsule(tmp_path / "capsule")
    before = tree(cap)
    result = _import(cap / "extra")
    assert result.exit_code == 2, result.output
    assert "sealed" in result.output
    assert tree(cap) == before
    assert nothing_added(cap)


def test_import_inspect_leaves_a_sealed_score_log_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seal_home(tmp_path / "nfhome", monkeypatch)
    cap = sealed_capsule(tmp_path / "capsule", {SCORES_FILENAME: ""})
    result = _import(cap)
    assert result.exit_code == 0, result.output
    assert (cap / SCORES_FILENAME).read_bytes() == b""
    assert len(capsule_scores(cap)) == 7
    assert verifies(cap)


@pytest.mark.parametrize(("seal", "exit_code"), [("no-digest-list", 0), ("no-envelope", 2)])
def test_import_inspect_leaves_an_old_or_unreadable_seal_capsule_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seal: str, exit_code: int
) -> None:
    cap = tmp_path / "capsule"
    seal_home(tmp_path / "nfhome", monkeypatch)
    if seal == "no-digest-list":
        sealed_capsule(cap, digests=False)
    else:
        (cap / ".seal").mkdir(parents=True)
    before = tree(cap)
    result = _import(cap)
    assert result.exit_code == exit_code, result.output
    assert tree(cap) == before


def test_import_inspect_into_an_existing_unsealed_capsule(tmp_path: Path) -> None:
    cap = tmp_path / "capsule"
    cap.mkdir()
    (cap / "capsule.yaml").write_text("run_id: open-run\n", encoding="utf-8")
    result = runner.invoke(
        app, ["eval", "import-inspect", str(VALID_LOG), "--capsule", str(cap)]
    )
    assert result.exit_code == 0, result.output
    assert len(read_scores(cap / SCORES_FILENAME)) == 7
    assert (cap / IMPORT_RECORD_PATH).is_file()
    assert (cap / "capsule.yaml").read_text(encoding="utf-8") == "run_id: open-run\n"


_LINKS = [
    "scores.jsonl",
    "extensions",
    "extensions/org.inspect",
    "extensions/org.inspect/import.json",
    "extensions/dev.novafabric.dataset-provenance",
]


@pytest.mark.parametrize("linked", _LINKS)
def test_import_inspect_never_follows_a_link_in_the_capsule(tmp_path: Path, linked: str) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    cap = tmp_path / "capsule"
    link = cap / linked
    link.parent.mkdir(parents=True)
    if link.suffix:
        (outside / "target").write_text("keep\n", encoding="utf-8")
        link.symlink_to(outside / "target")
    else:
        link.symlink_to(outside, target_is_directory=True)
    before_cap, before_outside = tree(cap), tree(outside)
    result = runner.invoke(
        app, ["eval", "import-inspect", str(VALID_LOG), "--capsule", str(cap)]
    )
    assert result.exit_code == 2, result.output
    assert "symlink" in result.output
    assert tree(outside) == before_outside
    assert tree(cap) == before_cap


def test_import_inspect_refuses_a_capsule_root_that_is_a_link(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "capsule"
    link.symlink_to(real, target_is_directory=True)
    result = _import(link)
    assert result.exit_code == 2, result.output
    assert "symlink" in result.output
    assert list(real.iterdir()) == []


@pytest.mark.parametrize(
    ("planted", "exit_code"), [(SCORES_FILENAME, 2), (_FACET, 0), (IMPORT_RECORD_PATH, 0)]
)
def test_import_inspect_does_not_follow_a_link_planted_after_its_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, planted: str, exit_code: int
) -> None:
    outside = tmp_path / "outside"
    outside.write_text("keep\n", encoding="utf-8")
    cap = tmp_path / "capsule"
    cap.mkdir()

    def check_then_plant(root: Path, **_kwargs: object) -> None:
        link = root / planted
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(outside)

    monkeypatch.setattr("novafabric._capsule_fs.refuse_capsule_links", check_then_plant)
    result = _import(cap)
    assert result.exit_code == exit_code, result.output
    assert outside.read_text(encoding="utf-8") == "keep\n"
    # A file written by rename replaces the link; an append refuses it.
    assert (cap / planted).is_symlink() is (exit_code == 2)


def test_import_inspect_invalid_log_fails(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        ["eval", "import-inspect", str(INVALID_LOG), "--capsule", str(tmp_path / "cap")],
    )
    assert result.exit_code == 2
    assert not (tmp_path / "cap").exists()


def test_import_inspect_missing_log_fails(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        ["eval", "import-inspect", str(tmp_path / "nope.json"), "--capsule", str(tmp_path / "cap")],
    )
    assert result.exit_code == 2


def test_second_import_is_refused_and_keeps_the_first_record(tmp_path: Path) -> None:
    cap = tmp_path / "capsule"
    args = ["eval", "import-inspect", str(VALID_LOG), "--capsule", str(cap)]
    assert runner.invoke(app, args).exit_code == 0
    record = cap / "extensions" / "org.inspect" / "import.json"
    before = (record.read_bytes(), (cap / "scores.jsonl").read_bytes())
    again = runner.invoke(app, args)
    assert again.exit_code == 2
    assert (record.read_bytes(), (cap / "scores.jsonl").read_bytes()) == before


def test_export_inspect_to_stdout(tmp_path: Path) -> None:
    cap = tmp_path / "capsule"
    runner.invoke(app, ["eval", "import-inspect", str(VALID_LOG), "--capsule", str(cap)])
    result = runner.invoke(app, ["eval", "export-inspect", str(cap)])
    assert result.exit_code == 0, result.output
    assert '"example/hello"' in result.output


def test_export_inspect_to_file_roundtrip(tmp_path: Path) -> None:
    cap = tmp_path / "capsule"
    out = tmp_path / "out" / "log.json"
    runner.invoke(app, ["eval", "import-inspect", str(VALID_LOG), "--capsule", str(cap)])
    result = runner.invoke(
        app, ["eval", "export-inspect", str(cap), "--output", str(out)]
    )
    assert result.exit_code == 0, result.output
    log = json.loads(out.read_text())
    assert log["version"] == 2
    assert log["eval"]["task"] == "example/hello"
    assert len(log["samples"]) == 2
    assert log["samples"][0]["scores"]["match"]["value"] == "C"


def test_export_inspect_capsule_without_scores(tmp_path: Path) -> None:
    cap = tmp_path / "empty"
    cap.mkdir()
    (cap / "capsule.yaml").write_text("run_id: no-scores\n", encoding="utf-8")
    result = runner.invoke(app, ["eval", "export-inspect", str(cap)])
    assert result.exit_code == 0, result.output
    assert '"total_samples": 0' in result.output


def test_export_inspect_not_a_directory(tmp_path: Path) -> None:
    result = runner.invoke(app, ["eval", "export-inspect", str(tmp_path / "nope")])
    assert result.exit_code == 2

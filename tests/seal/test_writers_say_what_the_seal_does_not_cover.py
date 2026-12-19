"""A writer that adds to a sealed capsule says that the seal does not cover what it wrote."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from .test_no_write_path_overwrites_a_sealed_file import (
    LIBRARY_WRITERS,
    _capture,
    _verify,
)
from .test_replay_capsule_verifies_when_sealed import (  # noqa: F401 -- fixtures
    _isolated,
    sealing,
)
from .test_uncovered_evidence import _captured, _seal

SAID = "the seal does not cover it"


def _score(capsule: Path) -> None:
    from novafabric.eval.scores import Score, append_score

    append_score(
        capsule / "scores.jsonl",
        Score(
            subject="sha256:" + "0" * 64,
            subject_kind="capsule",
            name="m",
            value=True,
            value_type="boolean",
            source="code",
            evaluator_id="e",
            eval_card_digest="sha256:" + "0" * 64,
        ),
    )


def _new_capsule(capsule: Path) -> None:
    from novafabric.capture.capsule import CapsuleWriter

    CapsuleWriter("01HXNEWRVN000000000000000A", capsule / "outputs").open()


#: Capture creates these two logs, so only a capsule sealed without one lets a writer add it.
SEALED_WITHOUT = {
    "LineageWriter.write": "lineage.jsonl",
    "record_asset_consumption": "assets.jsonl",
}

WRITERS = {
    **{name: call for name, (_, call) in LIBRARY_WRITERS.items()},
    "append_score": _score,
    "CapsuleWriter.open": _new_capsule,
}


@pytest.mark.usefixtures("sealing")
@pytest.mark.parametrize("name", [n for n in WRITERS if n not in SEALED_WITHOUT])
def test_a_writer_that_adds_to_a_sealed_capsule_says_so(
    name: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    capsule = _capture(tmp_path)

    with caplog.at_level(logging.WARNING):
        WRITERS[name](capsule)

    assert caplog.text.count(SAID) == 1, caplog.text
    assert _verify(capsule) == 0


@pytest.mark.parametrize("name", SEALED_WITHOUT)
def test_a_writer_that_adds_a_log_the_seal_never_saw_says_so(
    name: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    capsule = _captured(tmp_path)
    (capsule / SEALED_WITHOUT[name]).unlink(missing_ok=True)
    _seal(capsule, tmp_path)

    with caplog.at_level(logging.WARNING):
        WRITERS[name](capsule)

    assert caplog.text.count(SAID) == 1, caplog.text


@pytest.mark.parametrize("name", WRITERS)
def test_a_writer_says_nothing_about_an_unsealed_capsule(
    name: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    capsule = tmp_path / "capsule"
    (capsule / "outputs").mkdir(parents=True)

    with caplog.at_level(logging.WARNING):
        WRITERS[name](capsule)

    assert SAID not in caplog.text

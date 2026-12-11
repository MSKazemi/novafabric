"""``nova diff --media`` on a capsule whose ``model-calls.jsonl`` cannot be read.

``iter_media_parts`` raises ``CapsuleRequiredFileError`` for a stream that is
present but unusable (a link, a FIFO, a directory, an unreadable file). That
escaped ``diff_media`` as a traceback, which the CLI exited 1 on. The parts of
that side are unknown, so the media diff is refused with ``MediaDiffError``
("cannot compare"), and the CLI exits 2 with one line, like a missing capsule.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.diff.media import MediaDiffError, diff_media


def _capsule(tmp_path: Path, name: str, *, with_stream: bool = True) -> Path:
    d = tmp_path / name
    d.mkdir(parents=True)
    d.joinpath("capsule.json").write_text(json.dumps({"run_id": name}))
    if with_stream:
        record = {
            "model_call_id": "c1",
            "gen_ai.request.messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "media": {
                                "media_type": "image/png",
                                "content_hash": "sha256:" + "a" * 64,
                                "byte_size": 4,
                                "redacted": False,
                            },
                        }
                    ],
                }
            ],
        }
        d.joinpath("model-calls.jsonl").write_text(json.dumps(record) + "\n")
    return d


def _link_stream(capsule: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.jsonl"
    outside.write_text((capsule / "model-calls.jsonl").read_text())
    (capsule / "model-calls.jsonl").unlink()
    (capsule / "model-calls.jsonl").symlink_to(outside)


def _dir_stream(capsule: Path, _tmp_path: Path) -> None:
    (capsule / "model-calls.jsonl").unlink()
    (capsule / "model-calls.jsonl").mkdir()


def _fifo_stream(capsule: Path, _tmp_path: Path) -> None:
    (capsule / "model-calls.jsonl").unlink()
    os.mkfifo(capsule / "model-calls.jsonl")


@pytest.mark.parametrize(
    "spoil", [_link_stream, _dir_stream, _fifo_stream], ids=["symlink", "directory", "fifo"]
)
@pytest.mark.parametrize("side", ["A", "B"])
def test_an_unusable_stream_is_cannot_compare(tmp_path: Path, spoil: object, side: str) -> None:
    a, b = _capsule(tmp_path, "a"), _capsule(tmp_path, "b")
    assert callable(spoil)
    spoil(a if side == "A" else b, tmp_path)
    with pytest.raises(MediaDiffError, match=f"cannot read the media parts of capsule {side}"):
        diff_media(a, b)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-000 file")
def test_an_unreadable_stream_is_cannot_compare(tmp_path: Path) -> None:
    a, b = _capsule(tmp_path, "a"), _capsule(tmp_path, "b")
    stream = b / "model-calls.jsonl"
    stream.chmod(0)
    try:
        with pytest.raises(MediaDiffError, match="capsule B"):
            diff_media(a, b)
    finally:
        stream.chmod(0o644)


def test_a_missing_stream_still_means_no_parts(tmp_path: Path) -> None:
    a, b = _capsule(tmp_path, "a"), _capsule(tmp_path, "b", with_stream=False)
    result = diff_media(a, b)
    assert (result.parts_a, result.parts_b) == (1, 0)
    assert [p.verdict for p in result.pairs] == ["removed"]


def test_readable_streams_are_unaffected(tmp_path: Path) -> None:
    a, b = _capsule(tmp_path, "a"), _capsule(tmp_path, "b")
    result = diff_media(a, b)
    assert [p.verdict for p in result.pairs] == ["identical"]


def test_cli_exits_2_without_a_traceback(tmp_path: Path) -> None:
    from novafabric.cli.main import app

    a, b = _capsule(tmp_path, "a"), _capsule(tmp_path, "b")
    _dir_stream(b, tmp_path)
    result = CliRunner().invoke(app, ["diff", "--media", str(a), str(b)])
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)
    assert "Could not diff media" in result.output
    assert "cannot read the media parts of capsule B" in result.output

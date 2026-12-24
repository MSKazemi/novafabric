"""The documented script that lists files left by an interrupted S3 upload, run as written.

It must name only runs that really have no commit, and change nothing. ``boto3`` is replaced
by a stand-in that answers list calls and fails on any other.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

GUIDE = Path(__file__).resolve().parents[2] / "docs" / "ops" / "server-deployment.md"
OLD = datetime.now(timezone.utc) - timedelta(days=3)
NEW = datetime.now(timezone.utc) - timedelta(minutes=5)


def _script() -> str:
    section = GUIDE.read_text(encoding="utf-8").split("### Files left by an interrupted upload")[1]
    found = re.search(r"```python\n(.*?)```", section, re.DOTALL)
    assert found
    return found.group(1)


class _Bucket:
    """Pages of one object each. ``on_commits`` runs when the commits are listed."""

    def __init__(self, blobs: dict[str, datetime], commits: set[str], fail: str = "") -> None:
        self.blobs, self.commits, self.fail = blobs, commits, fail
        self.finishing: str | None = None

    def get_paginator(self, name: str) -> _Bucket:
        assert name == "list_objects_v2"
        return self

    def paginate(self, *, Bucket: str, Prefix: str) -> Iterator[dict[str, Any]]:  # noqa: N803
        if Prefix == "nova/blobs/":
            for key, stamp in self.blobs.items():
                yield {"Contents": [{"Key": Prefix + key, "LastModified": stamp, "Size": 10}]}
            if self.finishing:
                self.commits.add(self.finishing)
        else:
            assert Prefix == "nova/commits/"
            for run_id in self.commits:
                yield {"Contents": [{"Key": f"{Prefix}{run_id}.json"}]}
        if self.fail == Prefix:
            raise RuntimeError("AccessDenied")
        yield {}  # an empty page has no Contents


def _run(bucket: _Bucket, monkeypatch: pytest.MonkeyPatch) -> None:
    client = SimpleNamespace(client=lambda service, endpoint_url: bucket)
    monkeypatch.setitem(sys.modules, "boto3", client)
    exec(compile(_script(), "documented-script", "exec"), {})  # noqa: S102


def test_only_old_runs_without_a_commit_are_listed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    blobs = {
        "left/a": OLD, "left/b": OLD, "stored/a": OLD, "running/a": OLD, "running/b": NEW,
        "finishing/a": OLD,
    }  # fmt: skip
    bucket = _Bucket(blobs, {"stored"})
    bucket.finishing = "finishing"  # commits between the two listings
    _run(bucket, monkeypatch)
    assert capsys.readouterr().out == "left 2 files 20 bytes\n"


@pytest.mark.parametrize("folder", ["nova/blobs/", "nova/commits/"])
def test_a_failed_listing_reports_no_run(
    folder: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(RuntimeError, match="AccessDenied"):
        _run(_Bucket({"left/a": OLD}, set(), fail=folder), monkeypatch)
    assert capsys.readouterr().out == ""

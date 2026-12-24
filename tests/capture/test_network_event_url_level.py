"""What a network event keeps of the requested URL, by capture level."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from novafabric.capture.event_recorder import EventRecorder

_URL = "https://api.example:8443/v1/search;session=abc/items;v=1?q=my+question&page=2#part"


def _recorded(tmp_path: Path, url: str = _URL) -> str:
    recorder = EventRecorder(capsule_dir=tmp_path, run_id="r-1", capsule_id="r-1")
    recorder.record_network_event(method="GET", url=url, host="api.example", library="requests")
    assert recorder.drop_counts == {}
    (line,) = (tmp_path / "network_events.jsonl").read_text().splitlines()
    return str(json.loads(line)["url"])


@pytest.mark.parametrize("level", [None, "minimal", "standard"])
def test_below_forensic_the_query_fragment_and_path_parameters_are_dropped(
    level: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if level is None:
        monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    else:
        monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    assert _recorded(tmp_path) == "https://api.example:8443/v1/search/items"


@pytest.mark.parametrize("level", ["forensic", "air_gapped"])
def test_at_a_payload_level_the_url_is_kept(
    level: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    assert _recorded(tmp_path) == _URL


@pytest.mark.parametrize("url", ["https://api.example/v1/chat/completions", "http://[::1]:11434/"])
def test_a_plain_url_is_unchanged(
    url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "standard")
    assert _recorded(tmp_path, url) == url

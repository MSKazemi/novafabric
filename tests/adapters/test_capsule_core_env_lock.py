"""The shared adapter core serialises the installed-package list once per process.

That list is most of an ``env.lock``, and serialising it again for every capsule was most of
the CPU time of a small one: a Ray Serve replica could then keep about ten receipts a second.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric import _fast_yaml
from novafabric.adapters._capsule import AdapterCapture, begin_capture
from novafabric.capture import env


def _capture(store: Path) -> Path:
    cap = begin_capture(framework="t", run_name="r", data_dir=store)
    assert isinstance(cap, AdapterCapture)
    cap.finish()
    return cap.cap_dir


def test_a_second_capsule_reuses_the_package_list_and_writes_the_same_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(env, "_PYTHON_SECTION_CACHE", None)
    serialised: list[Any] = []
    dump = _fast_yaml.dump

    def spy(value: Any) -> str:
        if "python" in value:
            serialised.append(value)
        return dump(value)

    monkeypatch.setattr(_fast_yaml, "dump", spy)
    capsules = [_capture(tmp_path / "store") for _ in range(2)]
    assert len(serialised) == 1

    for capsule in capsules:
        for name in ("env.lock", "replay.yaml"):
            text = (capsule / name).read_text()
            assert text == yaml.dump(yaml.safe_load(text), allow_unicode=True)
        lock = yaml.safe_load((capsule / "env.lock").read_text())
        assert lock["python"]["installed_packages"]


def test_an_empty_environment_is_still_a_document() -> None:
    assert env.dump_env_lock({}) == yaml.dump({}, allow_unicode=True)

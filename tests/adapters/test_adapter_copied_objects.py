"""A copy of a wrapped framework object must run the copy, not the object it came from.

DSPy optimizers ``deepcopy`` a program and then change the copy; an instance attribute
holding a plain closure is copied by reference and silently ran the original.
"""
from __future__ import annotations

import asyncio
import contextlib
import copy
import importlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import yaml

FRAMEWORKS = {
    name: MagicMock()
    for name in ("dspy", "crewai", "autogen", "llama_index", "llama_index.core",
                 "haystack", "pydantic_ai")
}


class _Program:
    def __init__(self, tag: str) -> None:
        self.tag = tag

    def forward(self, q: str) -> str:
        return f"{self.tag}:{q}"

    async def aforward(self, q: str) -> str:
        return f"{self.tag}:{q}"


class _Engine:
    def __init__(self, tag: str) -> None:
        self.tag = tag

    def query(self, q: str) -> str:
        return f"{self.tag}:{q}"

    async def aquery(self, q: str) -> str:
        return f"{self.tag}:{q}"


class _Pipeline:
    def __init__(self, tag: str) -> None:
        self.tag = tag

    def run(self, q: str) -> str:
        return f"{self.tag}:{q}"

    async def run_async(self, q: str) -> str:
        return f"{self.tag}:{q}"


class _Agent:
    def __init__(self, tag: str) -> None:
        self.tag = tag
        self.name = "agent"

    def run_sync(self, q: str) -> str:
        return f"{self.tag}:{q}"

    async def run(self, q: str) -> str:
        return f"{self.tag}:{q}"


def _wrap(module: str, function: str, target: Any, data_dir: Path) -> Any:
    adapter = importlib.import_module(f"novafabric.adapters.{module}")
    return getattr(adapter, function)(target, data_dir=data_dir)


def _statuses(data_dir: Path) -> list[str]:
    return [yaml.safe_load(p.read_text())["status"] for p in data_dir.glob("*/capsule.yaml")]


@pytest.mark.parametrize(
    ("module", "function", "cls", "sync_name", "async_name"),
    [
        ("dspy", "wrap_program", _Program, "forward", "aforward"),
        ("llamaindex", "wrap_engine", _Engine, "query", "aquery"),
        ("haystack", "wrap_pipeline", _Pipeline, "run", "run_async"),
        ("pydantic_ai", "wrap_agent", _Agent, "run_sync", "run"),
    ],
)
def test_deepcopy_runs_the_copy_and_stays_captured(
    tmp_path: Path, module: str, function: str, cls: type, sync_name: str, async_name: str
) -> None:
    with patch.dict("sys.modules", FRAMEWORKS):
        original = _wrap(module, function, cls("orig"), tmp_path)
        clone = copy.deepcopy(original)
        clone.tag = "copy"

        assert getattr(clone, sync_name)("q") == "copy:q"
        assert asyncio.run(getattr(clone, async_name)("q")) == "copy:q"
        assert getattr(original, sync_name)("q") == "orig:q"

    assert _statuses(tmp_path) == ["success"] * 3


def test_a_failure_in_a_deepcopy_is_the_copys_and_is_recorded(tmp_path: Path) -> None:
    class _Failing(_Program):
        def forward(self, q: str) -> str:
            raise RuntimeError(self.tag)

    with patch.dict("sys.modules", FRAMEWORKS):
        clone = copy.deepcopy(_wrap("dspy", "wrap_program", _Failing("orig"), tmp_path))
        clone.tag = "copy"
        with pytest.raises(RuntimeError, match="copy"):
            clone.forward("q")

    assert _statuses(tmp_path) == ["failure"]


def test_deepcopy_of_a_wrapped_crew_copies_itself(tmp_path: Path) -> None:
    class _Crew:
        def __init__(self, tag: str) -> None:
            self.tag = tag

        def kickoff(self) -> str:
            return self.tag

        def copy(self) -> _Crew:
            return _Crew(self.tag)

    with patch.dict("sys.modules", FRAMEWORKS):
        clone = copy.deepcopy(_wrap("crewai", "wrap_crew", _Crew("orig"), tmp_path))
        clone.tag = "copy"

        assert clone.kickoff() == "copy"
        assert clone.copy().kickoff() == "copy"

    assert _statuses(tmp_path) == ["success"] * 2


def test_deepcopy_of_a_wrapped_agent_uses_its_own_executor(tmp_path: Path) -> None:
    class _Executor:
        def __init__(self, tag: str) -> None:
            self.tag = tag

        def initiate_chat(self) -> str:
            return self.tag

    class _Chat:
        def __init__(self, tag: str) -> None:
            self.tag = tag
            self.name = "chat"

        @contextlib.contextmanager
        def _create_or_get_executor(self) -> Iterator[_Executor]:
            yield _Executor(self.tag)

    with patch.dict("sys.modules", FRAMEWORKS):
        clone = copy.deepcopy(_wrap("autogen", "wrap_agent", _Chat("orig"), tmp_path))
        clone.tag = "copy"
        with clone._create_or_get_executor() as executor:
            assert executor.initiate_chat() == "copy"

    assert _statuses(tmp_path) == ["success"]


@pytest.mark.parametrize(
    ("module", "function", "cls", "sync_name", "async_name"),
    [
        ("dspy", "wrap_program", _Program, "forward", "aforward"),
        ("llamaindex", "wrap_engine", _Engine, "query", "aquery"),
        ("haystack", "wrap_pipeline", _Pipeline, "run", "run_async"),
        ("pydantic_ai", "wrap_agent", _Agent, "run_sync", "run"),
    ],
)
def test_shallow_copy_runs_the_copy_and_stays_captured(
    tmp_path: Path, module: str, function: str, cls: type, sync_name: str, async_name: str
) -> None:
    with patch.dict("sys.modules", FRAMEWORKS):
        original = _wrap(module, function, cls("orig"), tmp_path)
        clone = copy.copy(original)
        clone.tag = "copy"
        second = copy.copy(clone)
        second.tag = "second"

        assert getattr(clone, sync_name)("q") == "copy:q"
        assert asyncio.run(getattr(clone, async_name)("q")) == "copy:q"
        assert getattr(second, sync_name)("q") == "second:q"
        assert getattr(original, sync_name)("q") == "orig:q"

    assert _statuses(tmp_path) == ["success"] * 4


def test_shallow_copy_keeps_the_classes_own_copy_hook(tmp_path: Path) -> None:
    class _Own(_Program):
        def __copy__(self) -> _Own:
            clone = _Own.__new__(_Own)
            clone.__dict__.update(self.__dict__, tag="own-hook")
            return clone

    with patch.dict("sys.modules", FRAMEWORKS):
        original = _wrap("dspy", "wrap_program", _Own("orig"), tmp_path)
        assert copy.copy(original).forward("q") == "own-hook:q"

    # An instance that was never wrapped is copied as before.
    assert copy.copy(_Own("plain")).forward("q") == "own-hook:q"
    assert _statuses(tmp_path) == ["success"]


def test_pydantic_model_copy_runs_the_copy(tmp_path: Path) -> None:
    pydantic = pytest.importorskip("pydantic")

    class _Model(pydantic.BaseModel):
        tag: str

        def forward(self, q: str) -> str:
            return f"{self.tag}:{q}"

    with patch.dict("sys.modules", FRAMEWORKS):
        original = _wrap("dspy", "wrap_program", _Model(tag="orig"), tmp_path)
        assert original.model_copy(update={"tag": "copy"}).forward("q") == "copy:q"
        assert original.forward("q") == "orig:q"

    assert _statuses(tmp_path) == ["success"] * 2


def test_unwrapped_instances_and_subclasses_copy_as_before_the_patch(tmp_path: Path) -> None:
    class _Base(_Program):
        pass

    class _Slotted(_Base):
        __slots__ = ("extra",)

    class _Reduced(_Base):
        def __reduce__(self) -> tuple[Any, ...]:
            return (_Reduced, ("reduced",))

    class _Own(_Base):
        def __copy__(self) -> _Own:
            return _Own("own")

    with patch.dict("sys.modules", FRAMEWORKS):
        _wrap("dspy", "wrap_program", _Base("wrapped"), tmp_path)
        patched = _Base.__dict__["__copy__"]
        _wrap("dspy", "wrap_program", _Base("again"), tmp_path)
    assert _Base.__dict__["__copy__"] is patched  # patched once

    plain = _Base("plain")
    plain.items = []  # type: ignore[attr-defined]
    clone = copy.copy(plain)
    assert type(clone) is _Base and clone.__dict__ == plain.__dict__
    assert clone.items is plain.items  # type: ignore[attr-defined]
    slotted = _Slotted("s")
    slotted.extra = 1
    assert copy.copy(slotted).extra == 1
    assert copy.copy(_Reduced("x")).tag == "reduced"
    assert copy.copy(_Own("x")).tag == "own"

    # A __copy__ a parent gains after the patch is still the one used.
    _Program.__copy__ = lambda self: _Base("late")  # type: ignore[attr-defined]
    try:
        assert copy.copy(plain).tag == "late"
    finally:
        del _Program.__copy__  # type: ignore[attr-defined]


def test_a_class_that_refuses_the_patch_is_still_wrapped_and_runs(tmp_path: Path) -> None:
    class _Refusing(type):
        def __setattr__(cls, name: str, value: Any) -> None:
            raise RuntimeError("frozen class")

    class _Sealed(metaclass=_Refusing):
        tag = "sealed"

        def forward(self, q: str) -> str:
            return f"{self.tag}:{q}"

    with patch.dict("sys.modules", FRAMEWORKS):
        wrapped = _wrap("dspy", "wrap_program", _Sealed(), tmp_path)
        assert copy.copy(wrapped).forward("q") == "sealed:q"
    assert "__copy__" not in _Sealed.__dict__
    assert _statuses(tmp_path) == ["success"]


@pytest.mark.parametrize("registers", ["never", "after_the_dict", "no_memo"])
def test_a_deepcopy_that_does_not_register_the_clone_runs_a_complete_object(
    tmp_path: Path, registers: str
) -> None:
    """Such a copy keeps running its source; it must never run a half-built third object."""

    class _Crew:
        def __init__(self) -> None:
            self.tag = "orig"

        def kickoff(self) -> str:
            return f"{self.tag}:{self.late}"  # type: ignore[attr-defined]

        def copy(self) -> _Crew:
            return _Crew()

        def __deepcopy__(self, memo: dict[int, Any]) -> _Crew:
            clone = _Crew.__new__(_Crew)
            if registers == "no_memo":
                state = {key: copy.deepcopy(value) for key, value in self.__dict__.items()}
            else:
                state = copy.deepcopy(self.__dict__, memo)
            clone.__dict__.update(state)
            if registers == "after_the_dict":
                memo[id(self)] = clone
            return clone

    with patch.dict("sys.modules", FRAMEWORKS):
        original = _wrap("crewai", "wrap_crew", _Crew(), tmp_path)
        original.late = "late"  # type: ignore[attr-defined]
        assert copy.deepcopy(original).kickoff() == "orig:late"

    assert _statuses(tmp_path) == ["success"]

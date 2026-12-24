"""A send coroutine closed from another context must not raise on the way out.

The collector closes a dropped coroutine in whatever context it happens to run in,
where a ``ContextVar`` token made by the coroutine cannot be reset.
"""
from __future__ import annotations

import contextvars
from typing import Any, Callable, ContextManager, Generator

import pytest

from novafabric.capture import record_roles
from novafabric.capture.hooks import _aiohttp, _httpx, _layering, _wire_body
from novafabric.capture.hooks._hops import HopTrail


class _Suspend:
    def __await__(self) -> Generator[None, None, None]:
        yield


class _Request:
    url = "http://example.invalid/v1"


def _passing_through() -> ContextManager[None]:
    # Only a send made during another recorded send sets anything.
    if _httpx._recording_send.get() is None:
        _httpx._recording_send.set(_httpx._Send(object(), None))
    return _httpx._passing_through(_Request())


_SCOPES: dict[str, tuple[Callable[[], ContextManager[Any]], Callable[[], Any]]] = {
    "claim_request": (
        lambda: _layering.claim_request(_Request.url),
        _layering._claimed_request.get,
    ),
    "owning_send": (
        lambda: _httpx._owning_send(_Request(), HopTrail(_Request.url)),
        _httpx._recording_send.get,
    ),
    "passing_through": (_passing_through, _httpx._recording_send.get),
    "aiohttp_following": (
        lambda: _aiohttp._following(HopTrail(_Request.url)),
        _aiohttp._hop_trail.get,
    ),
    "unserved_sdk_call": (
        lambda: _wire_body.unserved_sdk_call("beta.messages"),
        _wire_body._unserved_surface.get,
    ),
    "sdk_call_scope": (
        lambda: record_roles.sdk_call_scope("call-1"),
        record_roles.current_sdk_call_id,
    ),
}


@pytest.mark.parametrize("name", sorted(_SCOPES))
def test_closing_from_another_context_is_silent_and_touches_nothing_there(name: str) -> None:
    enter, read = _SCOPES[name]

    async def send() -> None:
        with enter():
            await _Suspend()

    coroutine = send()
    contextvars.copy_context().run(coroutine.send, None)
    closer = contextvars.copy_context()
    before = closer.run(read)

    closer.run(coroutine.close)  # raised ValueError before the fix

    assert closer.run(read) == before


@pytest.mark.parametrize("name", sorted(_SCOPES))
@pytest.mark.parametrize("failing", [False, True])
def test_the_scope_is_still_restored_in_its_own_context(name: str, failing: bool) -> None:
    enter, read = _SCOPES[name]

    def check() -> None:
        with enter():
            if failing:
                raise KeyError(name)

    def run() -> None:
        if name == "passing_through":
            _passing_through()  # the outer send the block is to restore
        before = read()
        if failing:
            with pytest.raises(KeyError):
                check()
        else:
            check()
        assert read() == before

    contextvars.copy_context().run(run)


def test_an_abandoned_httpx_send_closes_with_generator_exit_only() -> None:
    hook = _httpx.HttpxHook.__new__(_httpx.HttpxHook)
    hook.library = "httpx"
    hook._should_record = lambda request: True  # type: ignore[method-assign]
    hook._record = lambda *args: None  # type: ignore[method-assign]

    async def original(request: Any) -> None:
        await _Suspend()

    class _Send(_Request):
        method = "POST"

    coroutine = hook._wrapped_send_async(_Send(), original=original)
    contextvars.copy_context().run(coroutine.send, None)

    contextvars.copy_context().run(coroutine.close)

    assert coroutine.cr_frame is None

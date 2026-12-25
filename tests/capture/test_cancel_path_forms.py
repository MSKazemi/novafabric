"""Which recorded request paths are a Gemini interaction cancel.

The reply to a cancel counts no token usage, so a cancel that is not recognised can count
the usage of an interaction twice, and a path wrongly recognised loses it.
"""

from __future__ import annotations

import time

import pytest

from novafabric.capture.hooks._wire_usage import _cancels_interaction

HOST = "https://generativelanguage.googleapis.com"
INTERACTIONS = "/v1beta/interactions"
VERTEX = "/v1beta1/projects/p/locations/us-central1/interactions"

CANCELS = [
    INTERACTIONS + "/int_1/cancel",
    INTERACTIONS + "/int_1/cancel/",
    INTERACTIONS + "/int_1/cancel//",
    INTERACTIONS + "/int_1//cancel",
    INTERACTIONS + "/int_1%2Fcancel",
    INTERACTIONS + "/int_1%2fcancel/",
    INTERACTIONS + "/int_1%252Fcancel",
    INTERACTIONS + "/int_1/cancel%2F",
    INTERACTIONS + "/int_1/%2F/cancel",
    INTERACTIONS + "/a%2Fb/cancel",
    VERTEX + "/int_1:cancel",
    VERTEX + "/int_1%3Acancel",
    VERTEX + "/int_1%3acancel/",
    VERTEX + "/int_1%253Acancel",
    VERTEX + "/int_1:cancel//",
]

NOT_CANCELS = [
    INTERACTIONS,
    INTERACTIONS + "/",
    INTERACTIONS + "/int_1",
    # an interaction, a resource or a model that is only *named* like a cancel
    INTERACTIONS + "/cancel",
    INTERACTIONS + "//cancel",
    INTERACTIONS + "%2Fcancel",
    INTERACTIONS + "/cancel%2F",
    INTERACTIONS + "/cancel-7",
    INTERACTIONS + "/int_1/cancellations",
    INTERACTIONS + "/int_1:cancelled",
    INTERACTIONS + "/:cancel",
    "/v1beta/interactions:cancel",
    "/v1beta/models/cancel:generateContent",
    "/v1beta/models/cancel-fx:generateContent",
    "/v1beta/cancel/interactions/int_1",
    # not the word, or not at the end
    INTERACTIONS + "/int_1cancel",
    INTERACTIONS + "/int_1%20cancel",
    INTERACTIONS + "/int_1/cancel%20",
    INTERACTIONS + "/int_1%2Fcancelled",
    INTERACTIONS + "/int_1%2Fcancel%2Fx",
    INTERACTIONS + "/int_1%3Fcancel",
    INTERACTIONS + "/int_1?next=/cancel",
    # another resource
    "/v1beta/operations/op_1:cancel",
    "/v1beta/batches/b_1/cancel",
]


@pytest.mark.parametrize("path", CANCELS)
def test_a_cancel_path_is_recognised(path: str) -> None:
    assert _cancels_interaction({}, HOST + path)


@pytest.mark.parametrize("path", NOT_CANCELS)
def test_a_path_that_only_looks_like_a_cancel_is_not_one(path: str) -> None:
    assert not _cancels_interaction({}, HOST + path)


def test_a_long_run_of_encoded_slashes_is_read_in_linear_time() -> None:
    """The captured program chooses the URL: 60 KB of ``%2F`` must not stall capture."""
    url = HOST + INTERACTIONS + "/" + "%2F" * 20_000 + "x"
    started = time.perf_counter()
    assert not _cancels_interaction({}, url)
    assert time.perf_counter() - started < 2.0

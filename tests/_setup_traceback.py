"""Add the whole traceback to a failed setup or teardown.

pytest leaves its own frames out of these reports. When the error is raised inside one of
them, what remains names no cause. Loaded by ``tests/conftest.py``.
"""

from __future__ import annotations

import traceback
from collections.abc import Generator
from typing import Any

import pytest


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, Any, Any]:
    report = yield
    if report.failed and call.when != "call" and call.excinfo is not None:
        whole = "".join(traceback.format_exception(call.excinfo.value))
        report.sections.append(("unfiltered traceback", whole))
    return report

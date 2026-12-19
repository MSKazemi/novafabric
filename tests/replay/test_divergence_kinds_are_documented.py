"""Every named divergence kind is in the divergence table, and the new report keys in the
field table.

A divergence kind is a public value (``replay_result.yaml``, ``divergence_reason``). The
table in ``docs/architecture/replay-modes.md`` is hand-written, so a kind added in
``replay/_errors.py`` without a row there is a documentation gap that nothing else catches:
``wire_request_mismatch`` and ``adapter_run_count_mismatch`` were such gaps until this test.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.replay import _errors

DOC = Path(__file__).resolve().parents[2] / "docs" / "architecture" / "replay-modes.md"


def _kinds() -> set[str]:
    found: set[str] = set()

    def walk(cls: type) -> None:
        for sub in cls.__subclasses__():
            kind = getattr(sub, "kind", None)
            if isinstance(kind, str):
                found.add(kind)
            walk(sub)

    walk(_errors.ReplayDivergenceError)
    return found


def _divergence_table() -> str:
    text = DOC.read_text(encoding="utf-8")
    start = text.index("| Divergence kind | When |")
    return text[start : text.index("Any divergence makes the result", start)]


def test_the_error_classes_define_kinds() -> None:
    kinds = _kinds()
    assert {"model_queue_exhausted", "hub_lookup_unserved"} <= kinds
    assert len(kinds) >= 10  # a refactor that hides the subclasses must not empty this guard


@pytest.mark.parametrize("kind", sorted(_kinds()))
def test_every_divergence_kind_has_a_row_in_the_divergence_table(kind: str) -> None:
    assert f"| `{kind}` " in _divergence_table() or f"`{kind}` /" in _divergence_table(), kind


def test_the_new_hub_kind_is_labelled_new_and_experimental() -> None:
    (row,) = [ln for ln in _divergence_table().splitlines() if ln.startswith("| `hub_lookup_unserved`")]
    assert "new" in row and "experimental" in row


def test_the_side_request_report_keys_are_documented_as_informational() -> None:
    text = DOC.read_text(encoding="utf-8")
    (row,) = [ln for ln in text.splitlines() if ln.startswith("| `replay_contract.side_requests_unserved`")]
    assert "side_requests_unserved_not_listed" in row
    assert "never a divergence" in row and "experimental" in row


def test_the_guide_states_the_second_divergence_and_the_client_coverage() -> None:
    guide = (DOC.parents[1] / "integrations" / "huggingface.md").read_text(encoding="utf-8")
    assert "hub_lookup_unserved" in guide and "model_calls_unconsumed" in guide
    assert "`httpx` or `httpx2`" in guide and "`requests` or `urllib3`" in guide
    row = [ln for ln in _divergence_table().splitlines() if ln.startswith("| `hub_lookup_unserved`")][0]
    assert "model_calls_unconsumed" in row

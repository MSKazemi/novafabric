"""A DSAR document of the wrong shape is refused, never read as something else."""

from __future__ import annotations

from typing import Any

import pytest

from novafabric.compliance.governance.dsar import assemble_dsar

_HMAC = "sha256:" + "0" * 64


@pytest.mark.parametrize("gaps", ["run-1", {"run-1": "lost"}, [""], [1], 1, None])
def test_gaps_that_are_not_a_list_of_ids_are_refused(gaps: Any) -> None:
    with pytest.raises(ValueError, match="gaps"):
        assemble_dsar(_HMAC, [], gaps=gaps)


@pytest.mark.parametrize("records", ["", {}, {"capsule_id": "run-1"}])
def test_records_that_are_not_a_list_are_refused(records: Any) -> None:
    with pytest.raises(ValueError, match="records"):
        assemble_dsar(_HMAC, records)

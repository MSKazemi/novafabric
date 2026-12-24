"""A very short secret-flag value is masked at its flag, not everywhere in an error text."""

from __future__ import annotations

import pytest

from novafabric.capture.secrets import mask_flag_values_in_text

ARGV = ["run", "--token", "1"]


@pytest.mark.parametrize(
    "quoted",
    ["--token 1", "--token=1", '"--token", "1"', "- --token\n  - '1'"],
)
def test_a_short_value_is_masked_where_it_follows_the_flag(quoted: str) -> None:
    out = mask_flag_values_in_text(f"job 1 rejected (exit 1): {quoted}", ARGV)
    assert out.startswith("job 1 rejected (exit 1): ")
    assert "[REDACTED" in out
    assert out.count("1") == 2


def test_a_longer_value_is_still_masked_everywhere() -> None:
    out = mask_flag_values_in_text("bad value hunter2", ["run", "--token", "hunter2"])
    assert "hunter2" not in out

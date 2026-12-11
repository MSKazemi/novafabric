"""Two secret-group rules in one structured string are both masked on target.

``_redact_named`` used offsets from the string as it was before the first rule
replaced anything, so after an AWS secret key was masked the URL password mask
landed off target and part of the password survived.
"""

from __future__ import annotations

import pytest

from novafabric.capture.secrets import redact_json_strings

PASSWORD = "CorrectHorseBatteryStaple99"
AWS_KEY = "A" * 20 + "b" * 20


@pytest.mark.parametrize(
    "value",
    [
        f"AWS_SECRET_ACCESS_KEY={AWS_KEY} DATABASE_URL=postgres://app:{PASSWORD}@db:5432/x",
        f"aws_secret_access_key={AWS_KEY} postgres://user:{PASSWORD}@db.example",
    ],
)
def test_no_part_of_the_url_password_survives(value: str) -> None:
    out = redact_json_strings({"command": value})
    text = str(out)
    assert AWS_KEY not in text
    for i in range(len(PASSWORD) - 5):
        assert PASSWORD[i : i + 6] not in text, text
    assert "@db" in text

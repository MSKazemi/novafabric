"""The default pack's documented NON-detections are true -- and stay documented.

``docs/architecture/run-capsule.md`` ("What the scanner detects, and what it does
not") tells users which secret formats ``gitleaks-core-v0`` does NOT catch, so that
nobody reads a zero-finding ``redaction-proof.json`` as "this capsule holds no
secret". Each case below is one bullet of that list.

If a new rule starts matching one of these, the test fails on purpose: move the
format from the "Not detected" list to the "Detected" paragraph, then drop the case.

Fixture tokens are assembled at runtime so the SOURCE never contains a contiguous
provider-shaped token: GitHub push protection scans the public mirror's bytes.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.capture.secrets import scan_text_rule_ids

DOC = Path(__file__).parents[2] / "docs/architecture/run-capsule.md"

_KEY_HEAD = "sk-" + "ant-api03-u8j"
_TAIL_ALNUM = "Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0OpAs2Df4GhJ7kL"
_KEY_TAIL = _TAIL_ALNUM[:33]

UNDETECTED: dict[str, tuple[str, str]] = {
    # case id: (sample text, phrase the doc's "Not detected" list must carry)
    "aws-secret-joined-by-hyphens": (
        "aws-secret-access-key-" + ("Ab3dEf6hIj/+" * 4)[:40],
        "joined to its key name by hyphens only",
    ),
    "aws-secret-after-a-parenthesis": (
        "aws_secret_access_key=(" + ("Ab3dEf6hIj/+" * 4)[:40] + ")",
        "any other character between the name and the value",
    ),
    "aws-secret-after-an-html-entity": (
        "&lt;SecretAccessKey&gt;" + ("Ab3dEf6hIj/+" * 4)[:40],
        "an HTML entity (`&gt;`, `&quot;`)",
    ),
    "aws-secret-bare-with-slash": (
        ("Ab3dEf6hIj/+" * 4)[:40],
        "bare 40-character AWS secret access key",
    ),
    "pinecone-legacy-uuid": ("3f2504e0-4f89-11d3-" + "9a0c-0305e82c3301", "bare UUID"),
    "named-value-of-letters": ("password=" + "correcthorsebattery", "only letters or only digits"),
    "named-value-that-is-short": ("password=" + "hunter2", "shorter than 8 characters"),
    "named-value-with-a-dollar": ("password=" + "$ecret99word", "starts with any other character"),
    "named-value-under-a-quoted-key": (
        '{"api_key": "' + "hunter2Correct!" + '"}', "a quoted name"
    ),
    "named-value-in-a-pair": (
        '{"name": "DB_PASSWORD", "value": "' + "hunter2Correct!" + '"}', "a `name` / `value` pair"
    ),
    "named-value-that-reads-as-code": (
        "password = " + "nova_test_12", "lower-case words joined by `_` or `.`"
    ),
    "named-value-after-another-arrow": (
        "password → " + "hunter2Correct!", "one after another arrow (`password → …`"
    ),
    "named-member": ("token->" + "hunter2Correct", "after `->` without quotes and without a space"),
    "named-php-property": (
        '["password":protected]=> string(15) "' + "hunter2Correct!" + '"', '`["password":protected]=>`'
    ),
    "named-value-with-another-name": ("DB_PASS=" + "hunter2Correct!", "any other name"),
    "named-paging-token": ("next_token=" + "tok1234567", "`next_token`"),
    "url-user-only": ("https://" + "S3cretPassw0rd" + "@git.example.com/r.git", "https://token@host"),
    "nested-password-assignment": ("user[password]=" + "hunter2Correct!", "user[password]=…"),
    "nested-key-parameter": ("/v1?filter[key]=" + "hunter2Correct!", "filter[key]=…"),
    "encoded-bearer": ("Bearer%20" + "hunter2Correct99xyz", "`Bearer%20…`"),
    "encoded-named-value": ("password%3A%20" + "hunter2Correct", "`password%3A%20…`"),
    "encoded-token-user": (
        "https%3A%2F%2F" + "S3cretPassw0rd" + "%40git.example.com", "`https%3A%2F%2F<token>%40host`"
    ),
    "encoded-url-with-letters-of-the-name-encoded": (
        "n=%26k%2565y%3D" + "hunter2Correct", "whose name is itself partly encoded"
    ),
    "encoded-url-after-a-semicolon": (
        "n=%3Fa%3D1%3Bkey%3D" + "hunter2Correct", "or that follows a `;`"
    ),
    "url-with-only-the-login-colon-encoded": (
        "https://nova%3A" + "hunter2Correct" + "@git.example.com/r", "`https://user%3A<password>@host`"
    ),
    "url-with-only-the-login-encoded": (
        "https://nova%3A" + "hunter2Correct" + "%40git.example.com/r", "(also with `%40`)"
    ),
    "url-with-only-the-slashes-encoded": (
        "https:%2F%2Fnova:" + "hunter2Correct" + "@git.example.com/r",
        "`https:%2F%2Fuser:<password>@host`",
    ),
    "url-with-only-the-first-colon-plain": (
        "https:%2F%2Fnova%3A" + "hunter2Correct" + "%40git.example.com%2Fr", "or fully encoded after it"
    ),
    "encoded-database-password-with-a-slash": (
        "postgres%3A%2F%2Fnova%3Aab%2F" + "hunter2pw" + "%40db%2Fnova", "before the\n  URL was encoded"
    ),
    "stripe-test-key": ("sk_" + "test_" + "4eC39HqLyjWDarjtT1zdp7dc", "Stripe test"),
    "bearer-without-a-digit": ("Bearer " + "abcdefGHIJKLmnopqrSTUVwx", "without a digit"),
    "azure-openai-hex32": ("0123456789abcdef" * 2, "Azure"),
    "email-address": ("jane.doe" + "@example.com", "email addresses"),
    # A database URL whose password reads as something else: `host:port/…`, a query, the
    # next URL, or the end of the string around it.
    **{
        f"database-password-{name}": ("postgres://nova:" + password + "@db/nova", phrase)
        for name, password, phrase in [
            ("with-a-query", "ab/?x=" + "hunter2pw", "`?name=`"),
            ("with-a-scheme", "ab/x://" + "hunter2pw", "`://`"),
            ("with-a-double-quote", 'ab/"' + "hunter2pw", 'unencoded space, quote `"`'),
            ("with-a-backslash", "ab/\\" + "hunter2pw", "backslash, `<` or `>`"),
        ]
    },
    # A password that reads as `port/path`, with nothing that shows the "@" ends a password.
    "url-password-like-a-port": (
        "redis://nova:123/" + "wordsonly" + "@cache", "starts like a port (1 to 5"
    ),
    "web-url-password-like-a-port": (
        "https://nova:123/" + "hunter2pw" + "@git.example/r", "a port number in a web URL"
    ),
    "web-url-password-before-a-bare-host": (
        "https://nova:ab/" + "wordsonly" + "@gateway", "a bare host name in a web URL"
    ),
    "ssh-url-password": ("ssh://nova:ab/" + "hunter2pw" + "@h.example/r", "in an `ssh` URL"),
    "object-store-password-of-words": (
        "s3://nova:ab/" + "wordsonly" + "@bucket", "only letters in an object-store"
    ),
    # A key split by a control sequence the scanner does not read. Each is the first
    # 16 characters, the sequence, then 33 more: no rule matches either part.
    **{
        f"split-by-{name}": (_KEY_HEAD + sequence + _KEY_TAIL, phrase)
        for name, sequence, phrase in [
            ("written-33", "\\33[31m", "`\\33[`"),
            ("caret-notation", "^[[31m", "^[["),
            ("written-backspace", "\\b", "`\\b`"),
            ("written-u0008", "\\u0008", "`\\u0008`"),
            ("carriage-return", "\r", "carriage return"),
            ("zero-width-space", "\u200b", "zero-width"),
            ("8-bit-nel", "\x85", "8-bit control byte"),
            ("osc-with-tab", "\x1b]0;a\tb\x07", "OSC or DCS string whose body holds a tab"),
            ("osc-with-backslash", "\x1b]0;C:\\x\x07", "a backslash or more than 4096 characters"),
            ("csi-over-64", "\x1b[" + "0;" * 33 + "m", "more than 64 parameter"),
        ]
    },
    # A key name directly followed by the value, with only control sequences between
    # them: no separator, so it is not read as a key and its value.
    **{
        f"aws-key-name-then-{name}": (
            "aws_secret_access_key" + sequence + ("Ab3dEf6hIj/+" * 4)[:40],
            "followed only by control sequences",
        )
        for name, sequence in [
            ("nothing", ""),
            ("colour", "\x1b[0m"),
            ("cursor-position", "\x1b[3;40H"),
            ("cursor-forward", "\x1b[5C"),
            ("erase-line", "\x1b[2K"),
            ("tab-forward", "\x1b[I"),
            ("backspace", "\x08"),
        ]
    },
    # Shape-only rules: a cursor movement ends the token.
    "shape-only-split-by-cursor-movement": (
        _TAIL_ALNUM[:20] + "\x1b[1C" + _TAIL_ALNUM[20:40],
        "cursor movement inside the token",
    ),
}


@pytest.mark.parametrize("case", sorted(UNDETECTED))
def test_documented_gap_is_really_not_detected(case: str) -> None:
    sample, _ = UNDETECTED[case]
    assert scan_text_rule_ids(sample) == [], (
        f"{case} is now detected: move it from the 'Not detected' list in "
        f"{DOC.relative_to(DOC.parents[2])} to the 'Detected' paragraph"
    )


@pytest.mark.parametrize("case", sorted(UNDETECTED))
def test_documented_gap_is_named_in_the_doc(case: str) -> None:
    _, phrase = UNDETECTED[case]
    text = DOC.read_text(encoding="utf-8")
    start = text.index("**Not detected**")
    section = text[start : text.index("\n## ", start)]
    assert phrase in section, f"{case}: the 'Not detected' list no longer mentions {phrase!r}"


@pytest.mark.parametrize("separator", [" ", "=", ": ", "\r", "\n", "\x1b[0m ", "\x1b[0m=\x1b[0m"])
def test_the_same_key_with_a_separator_is_detected(separator: str) -> None:
    """The boundary of the documented gap: any separator makes it a key and a value."""
    sample = "aws_secret_access_key" + separator + ("Ab3dEf6hIj/+" * 4)[:40]
    assert scan_text_rule_ids(sample) == ["aws-secret-access-key"]


def test_doc_states_the_proof_is_not_a_proof_of_absence() -> None:
    text = DOC.read_text(encoding="utf-8")
    assert "It is **not** proof that\na capsule contains no secret" in text

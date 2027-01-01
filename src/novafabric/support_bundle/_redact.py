"""Redaction pipeline for the support bundle (ADR-0187 D2/D3).

Deny-by-default posture: any mapping key matching :data:`DENY_KEY_PATTERN`
has its entire value subtree replaced by :data:`REDACTED` before the bytes
ever reach the staging directory. Environment-variable *values* are never
collected at all (names only — see ``_collect.collect_env_names``).

The ruleset is versioned so the bundle manifest can record exactly which
redaction rules were in force when the bundle was cut (ADR-0187 D4).
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections import deque
from collections.abc import Callable
from os.path import commonprefix
from typing import Any, Final
from urllib.parse import unquote

from novafabric._dsn import password_keyword_spans, url_credential_spans
from novafabric._percent_names import decode_parameter_names
from novafabric.capture._control_sequences import View
from novafabric.capture._url_params import (
    CODE_MIN_CHARS,
    INNER_APOSTROPHE,
    NESTED_CREDENTIAL_PARAMS,
    RECORDED_CREDENTIAL_PARAMS,
    flat_name,
    innermost_name,
)
from novafabric.capture.secrets import _NAMED_SECRET, _RULES, _secret_spans

#: Version of the redaction ruleset recorded in ``manifest.json``.
#: v2 adds line-level redaction (:func:`redact_line`) for log members.
#: v3 adds credential *value* patterns (:data:`_VALUE_SECRET_PATTERNS`), so a
#: bare token in free text is caught even when no key names it.
#: v4 applies the line rules to every string *value* of a structured payload, not
#: only to log lines, and adds URL userinfo (``scheme://user:password@``): a
#: ``database_url`` or an OTLP endpoint with a password shipped verbatim under a
#: key that names no secret (review storage-backup-14).
#: v5 adds the HTTP credential carriers: ``authorization``/``bearer``/``cookie``/
#: ``passphrase``/``passwd`` keys, the whole value of an ``Authorization`` or
#: ``Cookie``/``Set-Cookie`` header (so ``Bearer <x>``, ``Basic <x>`` and every
#: cookie pair go, not just the first word), a ``Bearer <token>`` anywhere, a JSON
#: Web Token, and the body of a PEM private-key block.
#: v6 adds the ``ticket`` query parameter (the single-use evidence-download ticket
#: of ``nova serve``) to the URL-query credentials.
#: v7 adds Google API keys, GitLab tokens and Stripe live keys as value patterns.
#: v8 redacts a quoted value under a secret-like key to its closing quote, not
#: only to its first space.
#: v9 adds the ``pwd``/``pepper`` keys (``PWD=`` in an ODBC string,
#: ``NOVA_PII_PEPPER``), the value after a secret command-line flag
#: (``--token <x>``) and the secret path of a Slack or Discord webhook URL.
#: v10 adds a token alone in an http(s) URL (``https://<token>@host``).
#: v11 adds Groq and Perplexity keys as value patterns.
#: v12 adds a ``code`` URL query value of 16 characters or more (an OAuth code, an
#: Azure Functions key).
#: v13 masks a URL password after a user name holding ``@``, and the password of a
#: database URL holding an unescaped ``/``, ``?`` or ``#``.
#: v14 matches Langfuse secret keys and OpenAI project, service and admin keys,
#: and Anthropic keys of any length, as the capture rule pack does. It also reads a
#: percent-encoded secret parameter name (``?pass%77ord=``) as written out, so the
#: rules that go by the name see it, and masks a nested parameter whose innermost name
#: is a secret one (``?user[password]=``).
#: v15 takes the URL-query names from the list a capsule is masked by, which adds
#: ``client_assertion``, and masks the value of each up to the next parameter, not
#: only to a ``,``. It reads a parameter after ``#`` and a JSON-escaped ``&``
#: (``\u0026``) too, and a nested one with percent-encoded brackets wherever it stands.
#: v16 masks a URL password holding an unescaped ``/``, ``?`` or ``#`` whatever the scheme,
#: and one holding a space or a quote in any URL but an http(s) or ws(s) one.
#: It also adds Together project and organization keys (``tgp_v1_``, ``tgo_v1_``).
#: v17 adds ``client_assertion`` as a key, so no separator is needed before it, and reads
#: a nested parameter that opens a form body (``user[password]=x&a=1``).
#: v18 adds the ``auth`` URL query parameter, and reads a repeated one (``auth[]=``,
#: ``code[0]=``) as the plain name, as the capsule scanner does.
#: v19 reads a secret parameter whose ``=``, or the separator before it, is percent-encoded
#: once or more: a URL in the parameter of another (``?next=%2Fcb%26token%3Dx``).
#: v20 reads percent-encoded JSON (``%22password%22%3A%22x%22``) by its keys, and masks
#: the password of a URL whose own punctuation is percent-encoded
#: (``postgresql%3A%2F%2Fu%3Ax%40h``). It masks a list or an object under a secret-like key
#: in a line of text whole, reads JSON inside a JSON string (``{\\"password\\": \\"x\\"}``),
#: knows a credential shape, ``Bearer`` or ``Basic`` right after an escape (``%2FAKIA…``,
#: ``\\nAKIA…``, ``\\x00AKIA…``) or a terminal colour code, and takes an apostrophe inside an
#: unquoted value (``?token=it's-x``) as part of it.
#: v21 adds the AWS key ids that start with ``ABIA``, ``ACCA`` or ``A3T``, and knows a colour
#: code written as ``\\33[0m``. It reads the value of a PHP dump (``["password"]=> string(1) "x"``).
#: v22 sees a header, a secret flag and ``-u user:password`` right after an escape written out
#: (``\\n--token x``), takes an apostrophe inside a ``Bearer`` credential as part of it, masks an
#: ``sk-`` key split by one and a quoted value that starts with ``;`` or ``,``, and reads
#: ``clientAssertion`` as ``client_assertion``. It also masks a key body that stands between
#: other text and an ``END`` line, as in an error message that quotes a key without its
#: ``BEGIN`` line.
#: v23 takes the next word into a password or secret value of fewer than four characters
#: when that word holds a digit or a sign (``password=ab x9y8…``), and reads the parts of a
#: ``Bearer`` credential after a ``:``.
#: v24 masks a quoted value that starts with ``;`` also when a space follows or the line was
#: cut off, and a single-quoted one that goes on after an apostrophe (``token='ab'cd'``).
#: v25 also reads a text without the characters that show nothing, in lines, key blocks,
#: key names and records (:func:`mask_as_read`).
#: v26 adds the names ``salt``, ``…_pass`` (and ``dbpass``, ``smtppass`` and the like),
#: ``basic_auth`` and its like, and a bare ``pass`` or ``auth`` before ``=`` or a closing
#: quote; and the secret path of a Microsoft Teams webhook URL. It also reads ``\\/`` as
#: ``/``, so that a URL or a token written with escaped slashes reads as one.
#: The same names are secret command-line flags (``--db-pass x``, ``--basic-auth u:p``).
#: v27 masks the rest of a split ``sk-`` key before ``:`` or ``=`` and over more
#: apostrophes, a quoted value that starts with the other quote, and the password in
#: ``auth: <user>:<password>``.
#: v28 masks a password that starts with ``;`` also when it holds no digit, and an ``sk-`` key
#: split by an apostrophe also when the rest is short and holds a digit, starts with ``-`` or
#: ``_``, or the apostrophe is written ``\\'``.
#: v29 takes up to four apostrophes in a row inside a ``Bearer`` credential (``ab''cd``).
#: v30 masks an ``sk-`` key split by an apostrophe also when the rest is a few letters (not an
#: English ending such as ``'s``) or the first part is long, and one word of 8 or more that
#: stands after ``;`` in a quoted value of a token or a key, without a digit. It also replaces
#: the whole line that holds a split ``sk-`` key, as no rule can tell where the key ends.
#: v31 masks a rest of letters after ``'sk-'`` also when ``:``, ``=``, ``>`` or a bracket
#: follows it, and a rest such as ``s-abcd`` that only starts like an English ending.
#: v32 adds the current LangSmith keys (``lsv2_pt_``, ``lsv2_sk_``, ``lsv2_tr_``) and GitHub
#: App installation tokens written as ``ghs_<app id>_<JSON Web Token>``; also the npm,
#: PyPI, Databricks, SendGrid, Google OAuth, Vault, age, xAI, account-wide OpenAI and
#: Telegram bot keys. It also replaces the line of a split ``sk-`` key whose rest reads like
#: the name of a secret with a sign after it.
REDACTION_RULESET_VERSION = "v32"

#: Placeholder written in place of any redacted value.
REDACTED = "[REDACTED]"

#: What shows nothing, as code point ranges: the format characters (Unicode ``Cf``), the
#: other characters that are ignored in display, and the controls that are no white space.
_UNSEEN_RANGES: Final = (
    (0x00, 0x08), (0x0E, 0x1A), (0x7F, 0x84), (0x86, 0x9F), (0xAD, 0xAD), (0x34F, 0x34F),
    (0x600, 0x605), (0x61C, 0x61C), (0x6DD, 0x6DD), (0x70F, 0x70F), (0x890, 0x891),
    (0x8E2, 0x8E2), (0x115F, 0x1160), (0x17B4, 0x17B5), (0x180B, 0x180F), (0x200B, 0x200F),
    (0x202A, 0x202E), (0x2060, 0x206F), (0x3164, 0x3164), (0xFE00, 0xFE0F),
    (0xFEFF, 0xFEFF), (0xFFA0, 0xFFA0), (0xFFF0, 0xFFFB), (0x110BD, 0x110BD),
    (0x110CD, 0x110CD), (0x13430, 0x1343F), (0x1BCA0, 0x1BCA3), (0x1D173, 0x1D17A),
    (0xE0000, 0xE0FFF),
)
#: One class, one pass. An ESC counts too, unless it starts a terminal sequence
#: (``ESC [`` or ``ESC ]``): the rules read those as they are.
_UNSEEN_RE: Final = re.compile(
    "["
    + "".join(rf"\U{first:08x}-\U{last:08x}" for first, last in _UNSEEN_RANGES)
    + r"]|\x1b(?![\[\]])"
)
_SPACES_RE: Final = re.compile(r"(\s+)")


def without_unseen(text: str) -> str:
    """*text* as a person reads it: without the characters that show nothing."""
    return _UNSEEN_RE.sub("", text)


def _as_written(masked: str, written: str) -> str:
    """*masked*, with each word that was left alone spelled as *written* spells it.

    Only unseen characters come back: without them the result is *masked*.
    """
    words: dict[str, deque[str]] = {}
    for word in _SPACES_RE.split(written)[::2]:
        words.setdefault(without_unseen(word), deque()).append(word)
    parts = _SPACES_RE.split(masked)
    for at in range(0, len(parts), 2):
        if same := words.get(parts[at]):
            parts[at] = same.popleft() if len(same) > 1 else same[0]
    return "".join(parts)


def mask_as_read(text: str, mask: Callable[[str], str]) -> str:
    """*mask* over *text*, with the characters that show nothing not hiding a shape.

    *mask* runs over a copy without them. What it takes out there is taken out, and every
    word it leaves alone is shown as written. It then runs over that result as it stands,
    because such a character can also set a path or a key apart from the word before it.
    Twice the work of *mask* at most, and only for a text that has such a character.
    """
    bare = without_unseen(text)
    if bare != text:
        masked = mask(bare)
        if masked != bare:
            text = _as_written(masked, text)
    return mask(text)

#: The key-name fragments that mark a secret. v1 had the first six; v5 adds the
#: HTTP credential carriers and two more password spellings; v9 adds ``pwd`` and
#: ``pepper``; v17 adds ``client_assertion``, but not ``client_assertion_type``, which
#: names a public format. One the query rule has masked is left to it: that rule keeps
#: the parameters after it.
_DENY_FRAGMENTS = (
    "token|secret|password|key|dsn|credential|authorization|bearer|cookie|passphrase|passwd|pwd|pepper"
    r"|client[_\-]?assertion(?![_\-]?type|=\[REDACTED\])"
    # v26: these count only where they end a name, so that ``passed``, ``bypass``,
    # ``salt_rounds``, ``auth_method`` and ``insecure_no_auth`` are not secret names.
    r"|(?<![A-Za-z0-9])salt(?![A-Za-z0-9_.\-])"
    r"|(?<=[_\-])pass(?![A-Za-z0-9_.\-])"
    r"|(?:pg|db|smtp|mysql|redis|ldap|ftp|proxy|admin|root|user|mail|sql)pass(?![A-Za-z0-9_.\-])"
    r"|(?:basic|proxy|smtp|registry|http)[_\-]?auth(?![A-Za-z0-9_.\-])"
    # A bare one is also an ordinary word (``PASS: test_x``, ``auth: ok``).
    r"""|(?<![A-Za-z0-9_.\-])(?:pass|auth)(?=[ \t]*=|\\*+["'])"""
)

#: Ruleset v1 — keys matching any of these fragments (case-insensitive)
#: are redacted wholesale. Mirrors the secret classes of ADR-0187 D2 and
#: the env-only secret precedent of ``novafabric.server.config``.
DENY_KEY_PATTERN = re.compile(f"({_DENY_FRAGMENTS})", re.IGNORECASE)

#: Ruleset v20 — what may stand right before a credential although it ends in a letter or a
#: digit: a percent escape, encoded up to three times, an escape of a JSON, Python, C or shell
#: string (``\\n``, ``\\x00``, ``\\033``), or a terminal sequence (``ESC[32m``), raw or as such a
#: string writes it. A look-behind has a fixed width, hence one per length.
_AFTER_ESCAPE = "|".join(
    rf"(?<={escape})"
    for escape in (
        *(rf"{percent}[0-9A-Fa-f]{{2}}" for percent in ("%", "%25", "%2525", r"\\x")),
        r"\\[abfnrtv]",
        r"\\u[0-9A-Fa-f]{4}",
        r"\\U[0-9A-Fa-f]{8}",
        *(rf"\\[0-7]{{{digits}}}" for digits in (1, 2, 3)),
        *(
            rf"{esc}\[[0-9;?]{{{width}}}[A-Za-z]"
            for esc in (r"\x1b", r"\\u001[bB]", r"\\x1[bB]", r"\\033", r"\\33", r"\\e")
            for width in range(12)
        ),
    )
)


def _unjoined(start: str, token_class: str) -> str:
    """The left boundary of a credential that begins with *start*: no *token_class* before it,
    unless that is the end of an escape. *start* comes first, so that the look-behinds are not
    tried at every position of a line."""
    return rf"(?={start})(?:(?<!{token_class})|{_AFTER_ESCAPE})"


def _inner_apostrophe(ends: str = "") -> str:
    """An apostrophe that belongs to an unquoted value, which also ends at one of *ends*.

    When the name of another secret and its separator follow (``token=x'secret": "y"``), the
    second value goes too: the first one takes the name with it, and nothing else would say
    that the second is a secret. No run passes an apostrophe outside a string, so a text full
    of them is read once.
    """
    name = rf"""[^\s"',;:=\\{ends}]"""
    return (
        rf"(?:'(?={name}*?(?:{_DENY_FRAGMENTS})){name}*+"
        r"""(?:\\*+["'])?\s*+[:=]\s*+"""
        r"""(?:\\++["']|"(?:[^"\\\r\n]|\\.)*+"?|'(?:[^'\\\r\n]|\\.)*+'?|(?=[^\s"',;]))|"""
        rf"{INNER_APOSTROPHE})"
    )


#: The start of a parameter whose value is quoted (``&password="x"``). A quote after the
#: ``=`` that ends the text around it looks the same, and costs nothing but a shorter value.
_QUOTED_PARAM = r"""(?:&|\\u0026|%(?:25)*+26)[A-Za-z0-9_.\-]{1,64}+=\\*+["']"""

#: Ruleset v20 — an arrow, ``:=`` or ``==`` between a name and its value, as Ruby, PHP and Perl
#: print a hash (``:password => "x"``). ``>`` may be escaped as in JSON or HTML.
_ARROW_HEAD = r"(?:>|\\++u003[eE]|&gt;)"
_TRUE_ARROW = rf"(?:[=:~\-]{{1,3}}+{_ARROW_HEAD}|[→⇒➔➜⟶⟹↦])"
_ARROW = rf"(?:{_TRUE_ARROW}|(?::=|={{2,3}}+)(?!{_ARROW_HEAD}))"
#: PHP prints ``[password] => x``, but ``environ[token] == x`` is code.
_AFTER_NAME = rf"""(?:\\*+["'])?(?:\s*{_ARROW}|\]\s*{_TRUE_ARROW})"""

#: Ruleset v2 — line-level form of the same deny classes, for free-text log
#: lines: any ``<something-token/secret/…> = value`` or ``…: value`` pair has
#: its value replaced. Applied by :func:`redact_line` to every log line
#: collected into the bundle (ADR-0187 bounded-log slice).
#:
#: The key is matched as a whole run of key characters, from its first
#: character, after a lookahead has found a deny fragment inside it. The earlier
#: form (``[…]*`` + fragment + ``[…]*``) matched the same spans but retried the
#: run from every position in it, so one long run with no separator (a hex dump,
#: a long identifier) cost time quadratic in its length, and every redacted line
#: and string value passes through here. Now each run is
#: scanned a bounded number of times. The suffix is possessive (``*+``) because
#: none of the separator characters is a key character, so giving one back can
#: never produce a match.
_LINE_SECRET = (
    r"""(?ix)(
        (?<![A-Za-z0-9_.\-])                   # start of a run of key characters
        (?=[A-Za-z0-9_.\-]*?(?:"""
    + _DENY_FRAGMENTS
    + r"""))                                   # ... that contains a deny fragment
        [A-Za-z0-9_.\-]*+                      # the whole key
        (?:SEPARATOR)\s*
    )(["'](?=[^\s,;"'])|)                      # group 2: the opening quote, or empty
    (?:                                        # a quoted value runs to its closing
        (?<=")(?:[^"\\\r\n]|\\.)++              # quote (or the end of the line when
      | (?<=')(?:[^'\\\r\n]|\\.)++              # it was cut off), a bare one to the
      | (?!\\++["'])[^\s"',;]                 # first space or delimiter, or to a
        (?:[^\s"',;&%\\]|(?!"""                # parameter with a quoted value
    + _QUOTED_PARAM
    + r""")[^\s"',;]|"""
    + _inner_apostrophe()
    + r""")*+
    )"""
)
#: v20: the quote after the name may be escaped.
_LINE_SECRET_RE = re.compile(_LINE_SECRET.replace("SEPARATOR", r"""(?:\\*+["'])?\s*[=:]"""))
#: The rest of an arrow whose first character that rule took for the separator, and the
#: backslash of an escaped quote after it.
_ARROW_REST_RE = re.compile(
    rf"""(?<=[=:])(?:[=:~\-]{{0,2}}+{_ARROW_HEAD}|={{1,2}})(?:\\++(?=["']))?"""
)
#: The dash of ``password->x`` was read as part of the name.
_ARROW_SECRET_RE = re.compile(
    _LINE_SECRET.replace("SEPARATOR", rf"{_AFTER_NAME}|(?<=-){_ARROW_HEAD}")
)

#: v21: a quoted value that starts with a space (``password => " x"``). The quote may also end a
#: string (``"token => " + x``): then an operator and a space, a comma or a bracket follows.
_SPACED_SECRET_RE = re.compile(
    r"(?<![A-Za-z0-9_.\-])(?=[A-Za-z0-9_.\-]*?(?:" + _DENY_FRAGMENTS + r"))[A-Za-z0-9_.\-]*+"
    rf"""(?:{_AFTER_NAME}|(?:\\*+["'])?\s*[=:]|(?<=-){_ARROW_HEAD})\s*"""
    r"""(?=["'][ \t]++(?![\r\n,;)\]}"']|[^\w\s]{1,2}(?:\s|\Z)|\Z))"""
    # Looked at only: when the quote ends a string, the next name may be in this "value".
    r"""(?="((?:[^"\\\r\n]|\\.)++)|'((?:[^'\\\r\n]|\\.)++))""",
    re.IGNORECASE,
)

#: v22: a quoted value that starts with ``;`` or ``,``. That quote often ends a string
#: (``"token=";``), so the delimiter must be followed by more than a space or a quote, and the
#: closing quote by a space, a delimiter or the end. v24: after ``;`` spaces may follow when a
#: digit stands before the closing quote, and a line that was cut off has no closing quote:
#: there a run of 8 or more with a digit, up to the end of the line, is the value.
_DELIMITED_SECRET_RE = re.compile(
    r"(?<![A-Za-z0-9_.\-])(?=[A-Za-z0-9_.\-]*?(?:" + _DENY_FRAGMENTS + r"))[A-Za-z0-9_.\-]*+"
    rf"""(?:{_AFTER_NAME}|(?:\\*+["'])?\s*[=:]|(?<=-){_ARROW_HEAD})\s*"""
    r"""(?=["'](?:[,;](?![\s"']|\Z)|;[ \t]++(?=[^"'\r\n0-9]*+[0-9]))"""
    # v27: also one that starts with the other quote (``token="'x"``).
    r"""|"'(?=[^\s"'()\[\]{}<>;,+]{4})|'"(?=[^\s"'()\[\]{}<>;,+]{4}))"""
    r"""(?="((?:[^"\\\r\n]|\\.)++)"(?![^\s,;)\]}&])|'((?:[^'\\\r\n]|\\.)++)'(?![^\s,;)\]}&])"""
    r"""|["'](;[ \t]*+(?=[^\s"'0-9]{0,64}+[0-9])[^\s"'()\[\]{}<>;,]{8,}+)(?=[\r\n]|\Z))""",
    re.IGNORECASE,
)

#: v28: a password that starts with ``;``, also without a digit. After a token or a key such a
#: value is more often code (``sep_token = "; and "``). The quote may still end a string, so no
#: bracket, ``=`` or ``+`` may stand in the value.
_SEMICOLON_START = r"""(?:;(?:[ \t]|\\++t)*+)[^\s"'()\[\]{}<>;,=+\\]"""
_PASSWORD_SEMICOLON_RE = re.compile(
    r"(?<![A-Za-z0-9_.\-])(?=[A-Za-z0-9_.\-]*?(?:password|passwd|passphrase|pwd))"
    r"[A-Za-z0-9_.\-]*+"
    rf"""(?:{_AFTER_NAME}|(?:\\*+["'])?\s*[=:]|(?<=-){_ARROW_HEAD})\s*"""
    rf"""(?="({_SEMICOLON_START}[^"\r\n()\[\]{{}}<>=+\\]*+)(?:"(?![^\s,;)\]}}&.:|>])|(?=[\r\n]|\Z))"""
    rf"""|'({_SEMICOLON_START}[^'\r\n()\[\]{{}}<>=+\\]*+)(?:'(?![^\s,;)\]}}&.:|>])|(?=[\r\n]|\Z)))""",
    re.IGNORECASE,
)

#: v30: after a token or a key, one word of 8 or more that closes the quoted value. Such a value
#: holds no space, which ``"; and "`` or ``"; print("`` in code do.
_WORD_AFTER_SEMICOLON = r"""(?:;(?:[ \t]|\\++t)*+)[^\s"'()\[\]{}<>;,=+\\]{8,}+"""
_ONE_WORD_SEMICOLON_RE = re.compile(
    r"(?<![A-Za-z0-9_.\-])(?=[A-Za-z0-9_.\-]*?(?:" + _DENY_FRAGMENTS + r"))[A-Za-z0-9_.\-]*+"
    rf"""(?:{_AFTER_NAME}|(?:\\*+["'])?\s*[=:]|(?<=-){_ARROW_HEAD})\s*"""
    rf"""(?="({_WORD_AFTER_SEMICOLON})"(?![^\s,;)\]}}&.:|>])"""
    rf"""|'({_WORD_AFTER_SEMICOLON})'(?![^\s,;)\]}}&.:|>]))""",
    re.IGNORECASE,
)

#: v24: a single-quoted value that goes on after an apostrophe (``token='ab'cd'``). Apart from
#: the line rule, which ends at that apostrophe, so that this can only mask more. The rest
#: holds no space: ``password='x'or token='y'`` keeps its second name.
_APOSTROPHE_QUOTED_RE = re.compile(
    r"(?<![A-Za-z0-9_.\-])(?=[A-Za-z0-9_.\-]*?(?:" + _DENY_FRAGMENTS + r"))[A-Za-z0-9_.\-]*+"
    rf"""(?:{_AFTER_NAME}|(?:\\*+["'])?\s*[=:]|(?<=-){_ARROW_HEAD})\s*'"""
    r"""((?:[^'\\\r\n]|\\.)++(?:(?<=[A-Za-z0-9\-])'(?=[A-Za-z0-9])(?:[^'\\\r\n\s&"]|\\.)++)++)""",
    re.IGNORECASE,
)

#: v23: a password or a secret can hold a space. Without quotes only the first word is its
#: value, and one of fewer than four characters is hardly all of it: the next word goes with
#: it if it holds a digit or a sign, as no word of a sentence does, and is no name with a
#: value of its own. Not for a token or a key, which holds no space.
_SHORT_FIRST_WORD_RE = re.compile(
    r"(?<![A-Za-z0-9_.\-])(?=[A-Za-z0-9_.\-]*?(?:password|passwd|passphrase|pwd|secret))"
    r"""[A-Za-z0-9_.\-]*+(?:\\*+["'])?\s*+[=:][ \t]*+"""
    # Not ``<``, ``=`` or ``>``: those are the rest of an arrow (``password => x``).
    r"""([^\s"',;&\[\\<=>]{1,3}+(?:[ \t]++|\\t)"""
    r"(?![-\[])(?![A-Za-z0-9_.\-]*+[=:])"
    r"""(?=[A-Za-z.?!():\-]*+[^A-Za-z.?!():\-\s"',;])"""
    r"""(?:[^\s"',;]|""" + _inner_apostrophe() + r"""){4,})""",
    re.IGNORECASE,
)

#: v21: what a PHP dump writes between the arrow and the value (``=> string(15) "x"``).
_PHP_STRING_RE = re.compile(
    r"""(?:\s|\\++[rnt])*+string(?:\([0-9]{1,20}\))?\s(?P<quote>\\*+["'])"""
)

#: Ruleset v20 — a secret-like key whose value is a list, an object, a tuple or a string with
#: escaped quotes; :func:`_structure_end` finds where that value ends. After a quoted key and
#: ``:`` any string counts, also one that starts with a space, a comma or a quote.
_SECRET_STRUCTURE_RE = re.compile(
    r"(?<![A-Za-z0-9_.\-])(?=[A-Za-z0-9_.\-]*?(?:" + _DENY_FRAGMENTS + r"))[A-Za-z0-9_.\-]*+"
    rf"""(?:(?:{_AFTER_NAME}|(?:\\*+["'])?\s*[=:]|(?<=-){_ARROW_HEAD})\s*(?=\\++["']|[\[({{])"""
    rf"""|\\*+["'](?:\s*(?:{_ARROW}|:)|\]\s*{_TRUE_ARROW})\s*(?=["']))"""
    r"""(?P<quote>\\*+["'])?""",
    re.IGNORECASE,
)
_STRUCTURE_PART_RE = re.compile(r"""(?P<slashes>\\*+)(?P<quote>["'])|[\[({]|[\])}]|\\++|[\r\n]""")
_AFTER_STRING = ("", ",", ":", "]", "}", ")", '"')

#: Ruleset v5 — an HTTP credential header. Its value is a scheme *and* a
#: credential (``Bearer <x>``, ``Basic <x>``) or a list of cookies
#: (``a=1; b=2``), so the key-driven rule above, which stops at the first space
#: or ``;``, would redact the scheme and keep the credential.
#:
#: The name may carry a prefix (``HTTP_AUTHORIZATION`` in a WSGI environ dump,
#: ``X-Authorization``, ``proxy_authorization``, ``HTTP_COOKIE``) and may be
#: quoted, also JSON-escaped (``\"Authorization\": \"…\"``). The separator is
#: ``:``/``=``, or the comma of a quoted ``('authorization', '…')`` pair. A value
#: that opens with a quote ends at the next quote; any other value runs to the end
#: of the line, because quotes *inside* it (``Cookie: a="x"; sid=…``,
#: ``Digest username="bob", response="…"``) do not end it.
#:
#: The match starts at the header word itself. A prefix ends in ``_`` or ``-``,
#: so it stays in the line untouched; matching it as well retried a long
#: ``a_a_a_…`` run from every segment.
_HEADER_WORDS = "(?:authorization|set[_-]cookie|cookie)"
_HEADER_SECRET_RE = re.compile(
    "("
    + _unjoined(_HEADER_WORDS, "[A-Za-z0-9]")
    + _HEADER_WORDS
    + r"""
        (?:
            (?:\\?["'])?\s*[:=]\s*         # Name: value / "Name": "value" / NAME=value
            | \\?["']\s*,\s*b?             # ('name', 'value') / (b'name', b'value')
        )
    )
    (?:(\\?["'])[^"'\\\r\n]*|[^\r\n]+)""",
    re.IGNORECASE | re.VERBOSE,
)
#: The same after an arrow that does not start with ``=`` or ``:``, always to the end of the line.
_HEADER_ARROW_RE = re.compile(
    _unjoined(_HEADER_WORDS, "[A-Za-z0-9]")
    + _HEADER_WORDS
    + rf"""(?:\\?["'])?\]?\s*{_TRUE_ARROW}\s*([^\r\n]+)""",
    re.IGNORECASE,
)

#: Ruleset v5 — a signature or credential carried in a URL query string: the
#: signed-URL parameters of S3 (``X-Amz-Signature``, ``X-Amz-Credential``,
#: ``X-Amz-Security-Token``), GCS (``X-Goog-Signature``, ``X-Goog-Credential``),
#: Azure SAS (``sig``) and the generic ``signature``/``token``/``access_token``;
#: v6 adds ``ticket`` (``nova serve``'s single-use download ticket); from v15 every
#: name of the capsule scanner's list, from v18 also ``auth``. ``key`` is not here: the
#: key rule above has it.
#: Only after ``?``, ``&``, ``;``, ``#`` or ``\u0026``, so prose like "sig=" in a
#: sentence is kept; the value runs to the next ``&``, ``#``, space or quote, so the other
#: parameters stay readable. ``code`` (v12) counts from 16 characters only: shorter
#: ones are status, country or error codes.
_QUERY_SECRET_NAMES = "ticket|" + "|".join(
    re.escape(name) for name in RECORDED_CREDENTIAL_PARAMS if name not in ("key", "code")
)
_PARAM_START = r"(?:[?&;#]|\\u0026)"
_QUERY_SECRET_RE = re.compile(
    rf"((?:{_PARAM_START}|(?<![A-Za-z0-9_.\-])(?=client_assertion=)"  # v17: or first in a body
    # v20: a ``code`` that opens a quoted one, with a digit: ``CONNECTION_REFUSED`` is none
    + r"""|(?<=["'])(?=code=[^&#\s"'\\0-9]*+[0-9]))(?:"""
    + _QUERY_SECRET_NAMES
    + r"""|code(?==(?:[^&#\s"'\\]|\\(?!u0026)){16}))=)(?!\\++["'])[^&#\s"'](?:[^&#\s"']|"""
    + _inner_apostrophe("&#")
    + ")*+",
    re.IGNORECASE,
)
_NAMED_SECRET_RE = re.compile(_NAMED_SECRET)
_QUERY_SECRET_NAME_RE = re.compile(_QUERY_SECRET_NAMES + "|code", re.IGNORECASE)

#: Ruleset v14 — a nested query parameter (``user[password]=``, ``token[]=``), which
#: the rules above miss because ``]`` stands between the name and its ``=``. The run is
#: possessive and cannot hold a separator it starts after, so the scan is linear.
_NESTED_PARAM_RE = re.compile(
    _PARAM_START + r"""((?:[^?&;=#\s"'\\]++|\\(?!u0026))*+)(?<=\])="""
)
#: Ruleset v15 — the innermost part of a nested name with percent-encoded brackets, up to
#: its ``=``: it can only be a query or a form body, so no separator is asked for and the
#: first parameter of a body is read too. ``x[token]=`` without one may be code. A part
#: that is an index starts no match, or a run of them would be read once per index.
_ENCODED_NESTED_RE = re.compile(
    r"""(%5[Bb](?![0-9]*+%5[Dd])(?:[^%?&;=#\s"'\\\[\]]|%(?!5[BbDd]))*+%5[Dd]"""
    r"""(?:%5[Bb][0-9]*+%5[Dd])*+)="""
)
#: Ruleset v17 — a nested name with plain brackets at the start of a word, up to its ``=``.
#: ``x[token]=y`` may be code, so :func:`_opens_a_form_body` decides.
_BODY_NAME_RE = re.compile(
    r"""(?<![^\s"'=:,(>])([A-Za-z0-9_.\-]++(?:\[[^\[\]\s"'&=]*+\])++)="""
)
_NEXT_PARAM_RE = re.compile(r"(?:&(?:amp;)?|\\u0026)[A-Za-z0-9_.%\[\]\-]{1,128}+=(?!=)")
_NESTED_VALUE_RE = re.compile(
    r"""(?!')(?:[^&#\s"'\\]|\\(?!u0026)|""" + _inner_apostrophe("&#") + ")++"
)
#: Where such a value may stop, and the apostrophe it may pass: for :func:`_value_ends`.
_VALUE_STOP_RE = re.compile(r"""[&#\s"']|\\(?=u0026)""")
_VALUE_APOSTROPHE_RE = re.compile(_inner_apostrophe("&#"))

#: Ruleset v19 — the parts of percent-encoded text, each escape encoded any number of times
#: (``%26``, ``%2526``): a parameter separator, or a run of name characters and the ``=``
#: after it, or any other escape. Every alternative takes all it can and none is read
#: twice, so the scan is linear. Since v20 the name may also be a JSON key: a quote, then
#: ``:``. A browser leaves that ``:`` as it is, and a form writes a space as ``+``.
_ESC = "%(?:25)*+"
_ENCODED_SPACE = rf"(?:\+|{_ESC}(?:2[0Bb]|0[9AaDd]))*+"
_ENCODED_SEPARATOR = rf"{_ESC}(?:3[Ff]|26|3[Bb]|23)"
_ENCODED_PART_RE = re.compile(
    rf"(?P<separator>\\u0026|{_ENCODED_SEPARATOR})"
    r"|(?P<name>(?:[A-Za-z0-9_.\-\[\]]"
    rf"|{_ESC}(?:[46][1-9A-Fa-f]|[57][0-9Aa]|5[BbDdFf]|3[0-9]|2[DdEe]))++)"
    rf"(?:(?P<equals>=|{_ESC}3[Dd])"
    rf"|(?P<colon>(?:{_ESC}5[Cc])*+{_ESC}2[27]{_ENCODED_SPACE}(?::|{_ESC}3[Aa]){_ENCODED_SPACE}))?"
    rf"|{_ESC}[0-9A-Fa-f]{{2}}"
)
#: One parameter value in such text, up to the next separator, plain or encoded.
_ENCODED_VALUE_RE = re.compile(
    rf"""(?:[^?&;#\s"'\\%]|\\(?!u0026)|(?!{_ENCODED_SEPARATOR})%)*+"""
)
#: Ruleset v20 — a value in percent-encoded JSON: a string up to its closing quote, which is
#: encoded as often as the opening one and has no backslash before it, or a number or a word
#: up to the next ``,``, ``}`` or ``]``. Anything else (a list, an object, JSON inside a
#: JSON string) runs to the end of the plain parameter, as does a string that was cut off.
#: ``'`` ends none of them: ``encodeURIComponent`` leaves it as it is.
_ENCODED_JSON_VALUE_RE = re.compile(
    rf"""\[REDACTED\](?={_ESC}(?:2[Cc]|7[Dd]|5[Dd])|[&#\s"',\]}}]|\Z)  # masked before
       | (?P<quote>{_ESC}2[27])
         (?:{_ESC}5[Cc](?:{_ESC}[0-9A-Fa-f]{{2}}|[^%&#\s"])|(?!(?P=quote))[^&#\s"])*+
         (?:(?P=quote))?
       | (?![%\[{{])
         (?:(?!{_ESC}(?:2[Cc]|7[Dd]|5[Dd]))[^&#\s"',\]}}])++
       | [^&#\s"]++""",
    re.VERBOSE,
)
_REPEATED_ESCAPE_RE = re.compile(r"%(?:25)++(?=[0-9A-Fa-f]{2})")

#: Ruleset v5 — the password of ``curl -u user:password`` (also ``--user``,
#: ``--proxy-user``, ``--user=``). The user name stays; ``-u user`` without a
#: colon carries no password and is left alone. Not ``-U``: other tools use it
#: for a plain user name (``psql -U nova``).
_USER_FLAGS = "(?:-u|--user|--proxy-user)"
_CLI_USER_PASSWORD_RE = re.compile(
    "("
    + _unjoined(_USER_FLAGS, r"\S")
    + _USER_FLAGS
    + r"""(?:\s+|=)["']?[^\s:"']+:)[^\s"'](?:[^\s"']|"""
    + _inner_apostrophe()
    + ")*+"
)

#: Ruleset v9 — a command-line flag whose *name ends* in a secret word, up to the
#: value: a space (``--token x``) or, in a printed argv list, the quote and comma
#: between two items. ``--token=x`` is the line rule's. ``--token-file`` and
#: ``--password-stdin`` take no secret and do not match.
_FLAG_START = _unjoined("--", r"[A-Za-z0-9_\-]")
_SECRET_FLAG = (
    _FLAG_START
    + r"--[A-Za-z0-9_\-]{0,64}?"
    r"(?:token|secret|password|passwd|passphrase|pwd|pepper|(?:api|access|secret)[_-]?key"
    # v26, as in _DENY_FRAGMENTS; here a ``-`` stands before a bare ``--salt`` or ``--pass``.
    r"|(?<![A-Za-z0-9])salt|(?<=[_\-])pass"
    r"|(?:pg|db|smtp|mysql|redis|ldap|ftp|proxy|admin|root|user|mail|sql)pass"
    r"|(?:basic|proxy|smtp|registry|http)[_\-]?auth)"
)
_SECRET_FLAG_RE = re.compile(_SECRET_FLAG, re.IGNORECASE)
#: A bare value needs four characters and does not start the next flag.
_FLAG_VALUE_RE = re.compile(
    "(" + _SECRET_FLAG + r"""(?:["']\s*,\s*|[ \t]+))"""
    r"""(?:(["'])(?:(?<=")[^"\r\n]+|(?<=')[^'\r\n]+)|(?![-\[<"'])(?:[^\s"',;]|"""
    + _inner_apostrophe()
    + "){4,})",
    re.IGNORECASE,
)

#: A flag with what stands before its value, and the two forms of the value, as
#: :data:`_FLAG_VALUE_RE` reads them: for :func:`_flag_value_spans`.
_FLAG_GAP_RE = re.compile(_SECRET_FLAG + r"""(?:["']\s*,\s*|[ \t]+)""", re.IGNORECASE)
_QUOTED_VALUE_RE = re.compile(r"""(["'])(?:(?<=")[^"\r\n]+|(?<=')[^'\r\n]+)""")
_VALUE_PIECE_RE = re.compile(r"""[^\s"',;]++|""" + _inner_apostrophe(), re.IGNORECASE)

#: Flags and bare names whose value a record masks and a log line keeps: a log holds them
#: too often, before words that are no secret.
_RECORD_FLAG = _FLAG_START + r"--(?:[A-Za-z0-9_]{1,32}-){0,4}(?:credentials?|auth|cookie)"
#: A name that says on its own that the next word is its value, as a word of a command.
RECORD_SECRET_WORD_RE = re.compile(
    rf"{_RECORD_FLAG}|password|passwd|passphrase", re.IGNORECASE
)
_RECORD_FLAG_VALUE_RE = re.compile(
    _RECORD_FLAG + r"""(?:["']\s*,\s*|[ \t]+|=)"""
    r"""(?:"([^"\r\n]+)|'([^'\r\n]+)|(?![-\[<])([^\s"',;]{4,}))""",
    re.IGNORECASE,
)
#: v27: ``auth: <user>:<password>``. A bare ``auth:`` mostly starts a message (``auth: ok``,
#: ``auth: error: refused``), so only two words joined by a colon count. Only the word is
#: consumed and the rest is looked ahead at, so that a pair inside another one is found too.
_AUTH_PAIR_RE = re.compile(
    _unjoined("(?i:auth)", r"[A-Za-z0-9_.\-]")
    + r"""(?i:auth)(?=[ \t]*+:[ \t]*+(?P<open>\\*+["'])?"""
    + r"""(?:(?i:basic|digest|plain|login|ntlm|simple)[ \t]++(?P<inner>\\*+["'])?)?+"""
    # The user: it may hold ``/``, ``\``, ``[1]`` and an apostrophe between two characters.
    + r"""(?P<user>(?:\[[A-Za-z0-9_.\-]{0,32}+\]|[^\s:"'\[\]{}<>]"""
    + r"""|(?<=[^\s:"'])'(?=[^\s:"']))++)"""
    + r"""(?P<closed>\\*+["'])?"""
    # After a quoted user, spaces may surround the colon before a quoted password.
    + r"""(?(closed)[ \t]*+:(?:[ \t]*+(?=\\*+["']))?|[ \t]*+:)"""
    + r"""(?!:|//)(?P<quote>\\*+["'])?+(?![A-Za-z][A-Za-z0-9+.\-]*+://)(?P<start>))"""
)
#: Punctuation, or a written line break, that may close a value of a known shape.
_SHAPE_END = r"""["'),;:.\]}>]*+(?:\\++[nrt])?\Z"""
#: A user and a value that are no user and password, each matched as a whole.
_AUTH_KEPT_PAIRS: Final = tuple(
    (re.compile(user), re.compile(value))
    for user, value in (
        (r"(?i:sha(?:1|224|256|384|512)|md5)\Z", "[0-9A-Fa-f]{16,}+" + _SHAPE_END),  # a digest
        (r"arn\Z", r"aws[a-z\-]*+:"),
        (r"did\Z", r"[a-z0-9]++:"),
        (  # an error code
            r"(?i:error|err|code|status|errno)\Z",
            r"(?:[0-9]{1,5}+|E[A-Z0-9_]{2,}+|[a-z]++(?:_[a-z]++)++)" + _SHAPE_END,
        ),
        (  # a time
            r"(?:[0-9]{4}-[0-9]{2}-[0-9]{2}T)?[0-9]{1,2}+\Z",
            r"[0-9]{2}(?::[0-9]{2}(?:[.,][0-9]++)?)?(?:Z|[+\-][0-9]{2}:?[0-9]{2})?" + _SHAPE_END,
        ),
        (  # A host or a file with a port or a line number. An address holds an ``@``.
            r"(?:localhost|[^@.]*+\.[^@]*+)\Z",
            r"[0-9]{1,5}+(?::[0-9]{1,5}+)?+" + _SHAPE_END,
        ),
    )
)
#: A password without quotes runs to white space. A quote ends it only where it can end the
#: string around the pair: before closing punctuation and a space, or before ``,"``.
_AUTH_BARE_RE = re.compile(
    r"""(?:[^\s"']++|["'](?![}\]),;.>]*+(?:\s|\Z)|[}\]]*+,["'{\[]))*+"""
)
_AUTH_QUOTE_RE = re.compile(r"""(?<!\\)(\\*+)(["'])|[\r\n]""")
#: More backslashes than any real nesting of escaped strings writes before a quote.
_MAX_QUOTE_OPENING: Final = 16


def _closing_quote(text: str, start: int, opening: str) -> int:
    """Where the string that *opening* (a quote and the backslashes before it) began ends.

    With *k* backslashes before the opening quote, the closing one has *k* too, or *k* more
    than a whole number of escaped pairs, and something that can follow a string comes after
    it. Without such a quote the string runs to the end of the line.
    """
    depth, quote = len(opening) - 1, opening[-1]
    # An escaped quote may be followed by the quote of the string that holds it.
    after = " \t\r\n,;:.)]}>\\\"'" if depth else " \t\r\n,;:.)]}>"
    other = "'" if quote == '"' else '"'
    for found in _AUTH_QUOTE_RE.finditer(text, start):
        if found.group(2) is None:
            return found.start()
        end = found.end()
        if (
            found.group(2) == quote
            and len(found.group(1)) % (2 * (depth + 1)) == depth
            and (
                end == len(text)
                or text[end] in after
                # The other quote ends the string around this one: ``{"m":"auth: 'a:b'"}``.
                or (text[end] == other and text[end + 1 : end + 2] in ("", *" \t\r\n,:)]}"))
            )
        ):
            return end - 1 - depth
    return len(text)


def _auth_pair_spans(text: str) -> list[tuple[int, int]]:
    """Where the passwords of ``auth: <user>:<password>`` are.

    Where a value ends is the same from every place inside it, so it is kept and used again:
    no part of *text* is scanned more than once for one kind of value.
    """
    spans: list[tuple[int, int]] = []
    ends: dict[str, int] = {}  # by opening quote, ``""`` for a value without one
    for pair in _AUTH_PAIR_RE.finditer(text):
        start = pair.start("start")
        opening = pair["quote"] or ("" if pair["closed"] else pair["inner"] or pair["open"] or "")
        end = ends.get(opening, -1)
        if start >= end:
            if not opening:
                bare = _AUTH_BARE_RE.match(text, start)
                assert bare is not None  # it also matches nothing
                end = bare.end()
                if text.startswith(('"', "'"), end):  # the backslashes belong to that quote
                    end = start + len(text[start:end].rstrip("\\"))
            elif len(opening) <= _MAX_QUOTE_OPENING:
                end = _closing_quote(text, start, opening)
            else:
                end = len(text)
            ends[opening] = end
        user = pair.span("user")
        kept = any(
            name.match(text, *user) and value.match(text, start, end)
            for name, value in _AUTH_KEPT_PAIRS
        )
        if end > start and not kept:
            spans.append((start, end))
    return spans


def _mask_auth_pairs(text: str) -> str:
    """*text* with each such password replaced, also one that shows only as it is read."""
    return mask_as_read(text, lambda seen: _mask_spans(seen, _auth_pair_spans(seen)))


def _with_auth_pairs(text: str, mask: Callable[[str], str]) -> str:
    """*mask* over *text*, and the passwords of ``auth: <user>:<password>`` as well.

    No rule of *mask* may lose the word it goes by to this one (``auth: a:x --password y``,
    with or without a character between them that shows nothing). So *mask* reads *text* as
    it is, and the pairs are replaced in what it returns: that only takes more away.

    A rule of *mask* may in turn take the word ``auth:`` (``password: auth: a:b``). So *mask*
    also reads *text* with the pairs replaced first, and where the two results differ only
    their common start and end are shown, both taken from the first one.
    """
    shown = _mask_auth_pairs(mask(text))
    paired = _mask_auth_pairs(text)
    if paired == text:
        return shown
    other = mask(paired)
    return shown if other == shown else _common_ends(shown, other)


def _common_ends(shown: str, other: str) -> str:
    """The start and the end of *shown* that *other* has too, with one mark between."""
    start = len(commonprefix([shown, other]))
    most = min(len(shown), len(other)) - start  # the two ends do not overlap
    end = min(len(commonprefix([shown[::-1], other[::-1]])), most)
    return shown[:start] + REDACTED + shown[len(shown) - end :]


#: ``password hunter2``: quoted, or a word that no sentence holds, with a digit or a sign.
_BARE_PASSWORD_RE = re.compile(
    r"""(?<![\w.\-])(?:password|passwd|passphrase)[ \t]+"""
    r"""(?:"([^"\r\n]+)|'([^'\r\n]+)"""
    r"""|(?![-\[<])(?=[A-Za-z.?!():\-]*+[^A-Za-z.?!():\-\s"',;])([^\s"',;]{4,}))""",
    re.IGNORECASE,
)

#: Ruleset v9 — an incoming-webhook URL is itself the credential: its path holds
#: the secret. The host and route stay, so the line says which service it was.
_WEBHOOK_URL_RE = re.compile(
    r"""((?:hooks\.slack(?:-gov)?\.com/(?:services|workflows|triggers)"""
    r"""|discord(?:app)?\.com/api/webhooks"""
    r"""|webhook\.office\.com/webhookb2|outlook\.office(?:365)?\.com/webhook(?:b2)?)/)"""
    r"""[^\s"'<>?#\[]+""",
    re.IGNORECASE,
)

#: Ruleset v5 — ``Bearer <token>`` outside a header (``curl -H``, an error message).
#: v22: an apostrophe between two characters of the credential belongs to it (``ab'cd``).
#: v29: up to four in a row (``ab''cd``, as YAML writes one inside single quotes).
_BEARER_RE = re.compile(
    _unjoined("bearer", "[A-Za-z0-9_]")
    + r"(bearer\s+)(?:[A-Za-z0-9._~+/=\-]|(?<=[A-Za-z0-9\-])'{1,4}+(?=[A-Za-z0-9])){8,}"
    # v23: and the parts after a ``:``, as in ``<key id>:<secret>``.
    r"(?::(?:[A-Za-z0-9._~+/=\-]|(?<=[A-Za-z0-9\-])'{1,4}+(?=[A-Za-z0-9])){4,})*",
    re.IGNORECASE,
)

#: Ruleset v22 — an ``sk-`` key split by an apostrophe (``sk-ab'…``, ``'sk-'…``, as a shell
#: joins it): too short on either side for the value patterns. What follows must start with a
#: letter or a digit and be no name of a secret with a value of its own, so that no flag or
#: key is taken. v27: also over more apostrophes, as they stand or as a shell writes one
#: inside single quotes, and whatever follows the key (``…: rejected``). v28: also written
#: ``\\'``, and a rest that starts with ``-`` or ``_``, or a shorter one that holds a digit.
#: v30: the first part may be long (the key was split in its middle), and a shorter rest of
#: letters counts after a first part that ends in a letter or a digit, unless it is what an
#: English word takes after an apostrophe (``sk-learn's``). v31: such an ending with more after a
#: ``-`` or ``_`` is part of the key, except after the library names ``sk-learn`` and
#: ``sk-image``; and a rest of eight letters or more counts whatever follows it, also after a
#: quoted ``'sk-'``.
#: The line that holds such a key is replaced whole (:func:`_without_split_key_lines`).
_APOSTROPHE = r"""(?:\\{0,4}+'(?:"'"')?)"""
_NO_SECRET_NAME_HERE = (
    r"(?!(?=[A-Za-z0-9_\-]*?(?i:" + _DENY_FRAGMENTS + r"))"
    r"""[A-Za-z0-9_\-]*+[\\"']*+\s*+[=:>\[\]])"""
)
#: ``sk-learn's-style``, ``sk-image's-based``: the two library names whose ``'s`` goes on.
_NOT_A_LIBRARY_ENDING = (
    r"""(?!(?:(?<=sk-learn')|(?<=sk-image')|(?<=sk-learn\\')|(?<=sk-image\\'))(?i:s)-)"""
)
def _split_key_pattern(guard: str) -> re.Pattern[str]:
    """The split-key pattern, with *guard* at the start of what follows an apostrophe."""
    middle = rf"(?:[A-Za-z0-9_\-]{{0,7}}+{_APOSTROPHE}){{0,4}}" + guard
    return re.compile(
        _unjoined("sk-", r"[A-Za-z0-9_\-]")
        + "sk-"
        + r"[A-Za-z0-9_\-]*+"
        + rf"(?:{_APOSTROPHE}{middle}"
        + r"(?:(?=[_\-]{0,16}+[A-Za-z0-9])[A-Za-z0-9_\-]{8,}+"
        + r"|(?=[A-Za-z_\-]{0,6}+[0-9])[A-Za-z0-9_\-]{1,7}+)"
        + rf"(?:{_APOSTROPHE}{guard}[A-Za-z0-9_\-]++)*+"
        + rf"|(?<=[A-Za-z0-9]){_APOSTROPHE}{middle}"
        + r"(?!(?i:s|t|d|m|ll|re|ve)(?![A-Za-z_\-]))"
        + _NOT_A_LIBRARY_ENDING
        + r"(?=[_\-]{0,6}+[A-Za-z])"
        + r"[A-Za-z_\-]{1,7}+(?![A-Za-z0-9_\-]))"
    )


_SPLIT_KEY_RE = _split_key_pattern(_NO_SECRET_NAME_HERE)
#: The same without that exception: it says which line is replaced whole. A rest that reads
#: like the name of a secret may as well be the end of the key, and a line that goes whole
#: leaves no value of that name behind.
_SPLIT_KEY_LINE_RE = _split_key_pattern("")

#: Ruleset v5 — ``Basic <base64>`` outside a recognised header (an escaped or
#: tuple-shaped header dump, a list of header pairs). The credential must hold a
#: digit, ``+``, ``/``, ``=`` or an upper-case letter after its first character, so
#: prose such as "basic authentication" is left alone.
_BASIC_RE = re.compile(
    _unjoined("(?i:basic)", "[A-Za-z0-9_]") + r"((?i:basic)\s+)"
    r"(?=[A-Za-z0-9+/][A-Za-z0-9+/]*[0-9+/=A-Z])"
    r"[A-Za-z0-9+/]{8,}={0,2}(?![A-Za-z0-9+/=])"
)

#: Ruleset v5 — a JSON Web Token: three base64url segments, the first two of
#: which start with ``eyJ`` (an encoded ``{"``). The double prefix keeps a
#: false positive on hashes or ids out of reach.
_JWT_RE = re.compile(
    _unjoined("eyJ", "[A-Za-z0-9_-]")
    + r"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
)

#: Ruleset v5 — a PEM private-key block in one string (a config value, a
#: multi-line log excerpt). The BEGIN and END lines stay so the reader can see
#: what was there; the body goes. An unterminated block is redacted to the end
#: when anything follows the BEGIN line (a lone BEGIN line is left as it is).
#: An OpenPGP ``PRIVATE KEY BLOCK`` counts too.
_PEM_BLOCK_RE = re.compile(
    r"(-----BEGIN ([A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?)-----)(?:.*?(-----END \2-----)|\s*\S.*\Z)",
    re.DOTALL,
)

#: Ruleset v5 — the tail of a PEM private-key block whose BEGIN line is not in
#: the text (a log tail that starts inside the block): every line before the END
#: line, from the start of the text, as long as each is base64 (any length, so a
#: short last line such as ``AbC=`` counts), blank, or an RFC 1421 header line
#: (``Proc-Type: 4,ENCRYPTED``, ``DEK-Info: …``). The three line forms cannot
#: match the same line, and a header line's ``[^\r\n]*`` already takes its
#: trailing blanks, so each line is matched one way only: rejecting a long
#: non-key text costs linear time, not time exponential in its line count.
_PEM_ORPHAN_BODY_RE = re.compile(
    r"\A(?:(?:[A-Za-z0-9+/=]+[ \t]*|[A-Za-z][A-Za-z0-9-]*:[^\r\n]*|[ \t]*)\r?\n)+"
    r"(?=-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----)"
)


#: Ruleset v3 — credential **value** patterns, as ``(rule_id, pattern)``.
#:
#: Why this exists: v1/v2 are key-driven — they only fire when a *key* names
#: a secret (``api_token=…``). A bare credential sitting in free text
#: ("provider rejected sk-ant-…") slipped through, which made a redacted
#: audit line a side channel for exactly what the capsule pipeline strips
#: (ADR-0191 D4 explicitly forbids that). These patterns close it.
#:
#: Scope: the **prefixed** rules of the capsule secret pack
#: (``novafabric.capture.secrets``, gitleaks-core-v0), whose distinctive
#: prefixes make a false positive nearly impossible (since pack 0.7.0 that
#: includes GitHub and AWS, and since 0.9.0 Slack, Google, GitLab and Stripe). The
#: AWS secret access key has no prefix and is matched only when its key name
#: anchors it, as in the pack.
#:
#: Deliberately **excluded**: the pack's entropy-only rules — a bare 64-hex
#: string, a bare 32- or 40-char alphanumeric, a bare UUID. Those match
#: content this pipeline must *preserve*: ``entry_hash``/``prev_hash`` chain
#: values, content addresses, capsule and run ids. Applying them here would
#: destroy the ADR-0191 D5 integrity guarantee to chase a low-confidence
#: match. A parity test fails CI if a new pack rule is neither covered here
#: nor listed as a deliberate exclusion.
_VALUE_SECRET_PATTERNS: tuple[tuple[str, str], ...] = (
    ("novafabric-api-key", r"nvfk_[A-Za-z0-9\-_]{8}_[A-Za-z0-9\-_]{30,60}"),
    # ADR-0205: webhook signing secret — same first-party posture as nvfk_.
    ("novafabric-webhook-secret", r"nvwh_[A-Za-z0-9\-_]{8}_[A-Za-z0-9\-_]{30,60}"),
    ("anthropic-api-key", r"sk-ant-[A-Za-z0-9\-_]{20,}"),
    (
        "openai-api-key",
        r"sk-(?:proj|svcacct|admin)-[A-Za-z0-9\-_]{20,}|sk-(?!ant-)[A-Za-z0-9]{20,}",
    ),
    ("huggingface-token", r"hf_[A-Za-z0-9]{34,50}"),
    ("replicate-api-key", r"r8_[A-Za-z0-9]{37}"),
    ("groq-api-key", r"gsk_[A-Za-z0-9]{40,}"),
    ("perplexity-api-key", r"pplx-[A-Za-z0-9]{40,}"),
    ("together-prefixed-key", r"tg[po]_v1_[A-Za-z0-9_\-]{40,}"),
    ("langfuse-key", r"[ps]k-lf-[A-Za-z0-9\-]{30,50}"),
    ("langsmith-key", r"ls__[A-Za-z0-9]{40,60}"),
    ("langsmith-api-key", r"lsv2_(?:pt|sk|tr)_[A-Za-z0-9_]{20,}"),
    ("weaviate-api-key", r"wcs_[A-Za-z0-9]{30,50}"),
    ("qdrant-api-key", r"qdrant_[A-Za-z0-9]{30,50}"),
    ("npm-token", r"npm_[A-Za-z0-9]{36,}"),
    ("pypi-token", r"pypi-AgE[A-Za-z0-9_\-]{50,}"),
    ("databricks-token", r"dapi[0-9a-f]{32}(?:-[0-9]{1,2})?(?![A-Za-z0-9])"),
    ("sendgrid-api-key", r"SG\.[A-Za-z0-9_\-]{16,}+\.[A-Za-z0-9_\-]{32,}+"),
    ("google-oauth-client-secret", r"GOCSPX-[A-Za-z0-9_\-]{20,}"),
    ("google-oauth-access-token", r"ya29\.[A-Za-z0-9_\-]{30,}"),
    ("vault-token", r"hv[sb]\.[A-Za-z0-9_\-]{24,}"),
    ("age-secret-key", r"AGE-SECRET-KEY-1[0-9A-Z]{50,}"),
    ("xai-api-key", r"xai-[A-Za-z0-9]{40,}"),
    ("openai-userless-key", r"sk-None-[A-Za-z0-9_\-]{20,}"),
    (
        "telegram-bot-token",
        r"(?:(?<=api\.telegram\.org/bot)|(?<=api\.telegram\.org/file/bot))"
        r"[0-9]{5,20}:[A-Za-z0-9_\-]{30,}+"
        # Also on its own, when the secret starts with ``AA``.
        r"|[0-9]{6,20}:AA[A-Za-z0-9_\-]{30,}+",
    ),
    # Before `github-token`, which would take a long app id for a whole token.
    (
        "github-app-installation-token",
        r"ghs_[0-9]+_eyJ[A-Za-z0-9_\-]{8,}(?:\.[A-Za-z0-9_\-]+)*",
    ),
    ("github-token", r"gh[pousr]_[A-Za-z0-9]{16,80}"),
    ("github-fine-grained-pat", r"github_pat_[A-Za-z0-9_]{22,}"),
    (
        "aws-access-key-id",
        _unjoined("A[3KSBC]", "[A-Za-z0-9]")
        + r"(?:(?:AKIA|ASIA)[0-9A-Z]{16}|(?:A3T[0-9A-Z]|ABIA|ACCA)[A-Z2-7]{16})(?![A-Za-z0-9])",
    ),
    (
        "aws-secret-access-key",
        r"(?i:(?:aws[_-]?)?secret[_-]?access[_-]?key|aws[_-]?secret[_-]?key)"
        r"(?:[\s\\\"']*[:=]+[\s\\\"']*|\s+)[A-Za-z0-9/+]{40}(?![A-Za-z0-9/+=])",
    ),
    ("slack-token", r"xox[baprs]-[A-Za-z0-9\-]{10,80}"),
    (
        "google-api-key",
        _unjoined("AIza", r"[A-Za-z0-9_\-]") + r"AIza[A-Za-z0-9_\-]{35}(?![A-Za-z0-9_\-])",
    ),
    (
        "gitlab-token",
        _unjoined("gl[a-z]", "[A-Za-z0-9]")
        + r"gl(?:pat|dt|rt|ptt|ft|soat|cbt|imt|oas|agent)-[A-Za-z0-9_\-]{20,}",
    ),
    (
        "stripe-live-key",
        _unjoined("[sr]k_live_", "[A-Za-z0-9_]") + r"(?:sk|rk)_live_[A-Za-z0-9]{16,}",
    ),
)

_VALUE_SECRET_RE = re.compile(
    "|".join(f"(?:{pattern})" for _rule_id, pattern in _VALUE_SECRET_PATTERNS)
)

#: Ruleset v4 — the password of a URL's userinfo. Greedy up to the authority's
#: *last* ``@``, so a password with an unescaped ``@`` is covered in full; the
#: scheme, user and host stay, so the value remains diagnosable. Since v16 it only
#: catches what :func:`_url_password_spans` does not: a user name holding a quote.
_URL_USERINFO_RE = re.compile(r"(://[^/\s:]*:)[^\s/?#]+@")
#: Ruleset v16 — a URL up to the ``:`` after its user name, or after its host when it has
#: no user name: the two look alike, so :func:`_url_password_spans` masks either.
_URL_USER_RE = re.compile(r"""://[^\s:"']*+:""")
_WEB_SCHEMES = ("http", "https", "ws", "wss")
#: How far a web URL runs: to a space, or to a quote that looks like a closing one.
_WEB_URL_RE = re.compile(r"""(?:[^\s"']|["'](?![\s,:;}\])>]|\Z))*+""")
#: Ruleset v20 — the same start of a URL with any of its punctuation percent-encoded, how far
#: such a URL runs, and the end of its password.
_ENCODED_URL_USER_RE = re.compile(
    rf"""(?::|{_ESC}3[Aa])(?:/|{_ESC}2[Ff]){{2}}(?:[^\s:"'&#%]|(?!{_ESC}3[Aa])%)*+(?::|{_ESC}3[Aa])"""
)
_ENCODED_URL_RE = re.compile(r"""(?:[^\s"'&#]|'(?![\s,:;}\])>]|\Z))*+""")
_ENCODED_AT_RE = re.compile(rf"@|{_ESC}40")
_END_OF_LINE_RE = re.compile(r"[\r\n]|\Z")
#: Ruleset v10 — a token alone as http(s) userinfo: 20+ characters mixing letters
#: and digits, so a plain user name (``git@``, ``alice@``) stays.
_URL_TOKEN_RE = re.compile(
    # No word boundary before the scheme: in escaped log text the URL follows a
    # letter (``\nhttps://``), and the capsule scanner catches it there.
    r"(?i)(https?://)"
    r"(?=[a-z_\-]{0,511}[0-9])(?=[0-9_\-]{0,511}[a-z])[a-z0-9_\-]{20,512}@"
)


def _nested_name_is_secret(name: str, value_chars: int = CODE_MIN_CHARS) -> bool:
    """Whether the innermost name of ``a[b]`` is a secret one; ``[]`` and ``[0]`` are none.

    Only the innermost: in ``token_filter[status]=active`` the value is no secret.
    ``code`` and ``auth`` are left out, as ``filter[code]=`` usually holds a plain one. A
    name with nothing but indexes (``auth[]``) is no nested one and counts as without them.
    """
    flat = flat_name(name).lower()
    if flat == "code":
        return value_chars >= CODE_MIN_CHARS
    innermost = innermost_name(name)
    if flat in RECORDED_CREDENTIAL_PARAMS:
        return True
    return bool(innermost) and bool(
        DENY_KEY_PATTERN.search(innermost)
        or innermost.lower() in ("ticket", *NESTED_CREDENTIAL_PARAMS)
    )


def _value_ends(line: str) -> Callable[[int], int]:
    """``end(start)``: where :data:`_NESTED_VALUE_RE` ends a value of *line* at *start*.

    *start* itself when there is none. A value that a rule refuses does not end the
    search inside it, so one long run can hold the start of many. Each place a value may
    stop is found once, and each apostrophe is passed once, so asking for every one of
    them costs time in proportion to the length of *line*.
    """
    stops: list[int] | None = None
    ends: dict[int, int] = {}  # from an apostrophe that was passed

    def end(start: int) -> int:
        nonlocal stops
        if line.startswith("'", start):
            return start
        if stops is None:
            stops = [found.start() for found in _VALUE_STOP_RE.finditer(line)]
        passed: list[int] = []
        at = start
        while True:
            index = bisect_left(stops, at)
            stop = stops[index] if index < len(stops) else len(line)
            if stop in ends:
                stop = ends[stop]
                break
            found = _VALUE_APOSTROPHE_RE.match(line, stop) if line.startswith("'", stop) else None
            if found is None:
                break
            passed.append(stop)
            at = found.end()
        for apostrophe in passed:
            ends[apostrophe] = stop
        return stop

    return end


def _opens_a_form_body(name: str, line: str, start: int, end: int) -> bool:
    """Whether ``name=value``, with no separator before it, is a parameter and not code.

    Another parameter follows it, or the capture rule for a value after its name takes the
    value for a secret (``user[password]=hunter2x9``).
    """
    if _NEXT_PARAM_RE.match(line, end):
        return True
    # The rule looks at the first characters of a value only.
    value = line[start : min(end, start + 200)]
    return bool(_NAMED_SECRET_RE.search(f"{innermost_name(name)}={value}"))


def _nested_spans(
    line: str,
    pattern: re.Pattern[str],
    is_parameter: Callable[[str, str, int, int], bool] = lambda _name, _line, _start, _end: True,
) -> list[tuple[int, int]]:
    """Where the value after each secret nested name *pattern* finds in *line* is.

    A value under another name is not skipped: it may hold a URL with a secret of its own.
    """
    spans: list[tuple[int, int]] = []
    value_end = _value_ends(line)
    done = 0
    for match in pattern.finditer(line):
        if match.start() < done:
            continue
        name = unquote(match[1])
        if not _nested_name_is_secret(name):
            continue
        start = match.end()
        end = value_end(start)
        if (
            end > start
            and _nested_name_is_secret(name, end - start)
            and is_parameter(match[1], line, start, end)
        ):
            done = end
            spans.append((start, done))
    return spans


def _names_a_secret(name: str) -> bool:
    """Whether a rule here goes by *name*; never a name that would break the line."""
    return name.isprintable() and bool(
        DENY_KEY_PATTERN.search(name)
        or _QUERY_SECRET_NAME_RE.fullmatch(name)
        or _nested_name_is_secret(name)
    )


def redact_value(value: Any) -> Any:
    """Recursively redact *value* per ruleset v1.

    - dict: any key matching :data:`DENY_KEY_PATTERN` has its whole value
      (including nested structures) replaced by :data:`REDACTED`; other
      values are recursed into.
    - list/tuple: each element is recursed into; a ``[name, value]`` pair
      whose name matches :data:`DENY_KEY_PATTERN` (a header list such as
      ``[["Cookie", "sid=…"]]``) has its value replaced, as a dict key would.
    - str: the line rules of :func:`redact_line` (ruleset v6) — a credential
      under a key that names no secret is still a credential.
    - other scalars: returned unchanged.
    """
    if isinstance(value, dict):
        redacted: dict[Any, Any] = {}
        for key, val in value.items():
            if isinstance(key, str) and DENY_KEY_PATTERN.search(without_unseen(key)):
                redacted[key] = REDACTED
            else:
                redacted[key] = redact_value(val)
        return redacted
    if isinstance(value, (list, tuple)):
        name = without_unseen(value[0]) if value and isinstance(value[0], str) else ""
        if len(value) == 2 and DENY_KEY_PATTERN.search(name):
            return [value[0], REDACTED]
        items: list[Any] = []
        after_flag = False
        for item in value:
            items.append(REDACTED if after_flag else redact_value(item))
            after_flag = isinstance(item, str) and bool(
                _SECRET_FLAG_RE.fullmatch(without_unseen(item))
            )
        return items
    if isinstance(value, str):
        return redact_line(value)
    return value


def _structure_end(text: str, start: int, opening: str = "") -> int:
    """Where the list, object or tuple that starts at *start* ends, or the string if *opening*.

    *opening* is the quote before *start* with its backslashes. Brackets inside a string do
    not count. Inside a JSON string each quote has backslashes of its own, and more of them
    when it belongs to the text of a value; fewer end the text around it. One that was cut
    off ends with the text, a string with the line.
    """
    depth = 0
    quote, level = opening[-1:], len(opening) - 1
    for part in _STRUCTURE_PART_RE.finditer(text, start):
        found = part["quote"]
        if found is None:
            if opening and part[0] in "\r\n":
                return part.start()
            if quote or part[0][0] in "\\\r\n":
                continue
            depth += 1 if part[0] in "[({" else -1
            if depth <= 0:
                return part.end()
            continue
        slashes = len(part["slashes"])
        if not quote:
            # In plain text an apostrophe after a letter opens nothing.
            if found == '"' or not text[max(0, part.start() - 1)].isalnum():
                quote, level = found, slashes
        elif slashes < level and found == '"':
            return part.start()
        elif found == quote and slashes % (2 * (level + 1)) == level:
            after = text[part.end() : part.end() + 1]
            if found == "'" and slashes > level and after not in _AFTER_STRING:
                continue  # an escaped apostrophe of a Python dict inside a JSON string
            if opening:
                return part.end() - 1 - level
            quote = ""
    return len(text)


def _secret_structure_spans(text: str) -> list[tuple[int, int]]:
    """Where the lists, objects and escaped strings under the secret-like keys of *text* are."""
    spans: list[tuple[int, int]] = []
    masked = -1
    for found in _SECRET_STRUCTURE_RE.finditer(text):
        start = found.end()
        if start > masked:
            masked = _structure_end(text, start, found["quote"] or "")
            if masked > start:
                spans.append((start, masked))
    return spans


def _url_password_spans(text: str) -> list[tuple[int, int]]:
    """Where the URL passwords of *text* are, in order and apart from each other.

    A password that is not escaped may hold anything, so it is taken to run to the last
    ``@`` of the line: too much rather than too little. ``db:5432/x is down, ask a@b.c``
    loses all from the port to that ``@``. In a web URL it stops at a space or a closing
    quote, because log lines are full of those with an ``@`` further on.

    Each end is looked up once and reused, so the time is linear in the length of *text*.
    """
    spans: list[tuple[int, int]] = []
    masked = line_end = line_at = web_end = web_at = -1
    for found in _URL_USER_RE.finditer(text):
        start = found.end()
        if start <= masked:
            continue
        if text[max(0, found.start() - 5) : found.start()].lower().endswith(_WEB_SCHEMES):
            if start > web_end:
                run = _WEB_URL_RE.match(text, start)
                web_end = run.end() if run else start
                web_at = text.rfind("@", start, web_end)
            at = web_at
        else:
            if start > line_end:
                end = _END_OF_LINE_RE.search(text, start)
                line_end = end.start() if end else len(text)
                line_at = text.rfind("@", start, line_end)
            at = line_at
        if at > start:
            spans.append((start, at))
            masked = at
    return spans


def _encoded_url_password_spans(text: str) -> list[tuple[int, int]]:
    """:func:`_url_password_spans` for a URL whose own punctuation is percent-encoded.

    Such a URL is the value of a parameter, so its password is taken to run to the last
    ``@`` before the next plain ``&``, ``#``, space or closing quote.
    """
    spans: list[tuple[int, int]] = []
    if "%" not in text:
        return spans
    ends = [found.start() for found in _ENCODED_AT_RE.finditer(text)]
    run_end = masked = -1
    for found in _ENCODED_URL_USER_RE.finditer(text):
        start = found.end()
        if start <= masked:
            continue
        if start > run_end:
            run = _ENCODED_URL_RE.match(text, start)
            run_end = run.end() if run else start
        last = bisect_left(ends, run_end) - 1
        if last >= 0 and ends[last] > start:
            masked = ends[last]
            spans.append((start, masked))
    return spans


def _decode_fully(text: str) -> str:
    """*text* percent-decoded, however many times each of its escapes was encoded."""
    return unquote(_REPEATED_ESCAPE_RE.sub("%", text))


def _encoded_parameter_spans(text: str) -> list[tuple[int, int]]:
    """Where the values of the secret parameters inside percent-encoded text are.

    A name counts when its ``=`` is encoded, or a separator before it is. Without a
    separator only the names the key rule goes by count, as in plain text.

    A value is taken to run to the next plain ``&``, ``#``, space or quote. An encoded
    ``&`` in it may be part of the secret, so the encoded parameters after it go too.

    A key of percent-encoded JSON counts by the names a mapping key goes by, and its value
    ends where the JSON value does.
    """
    spans: list[tuple[int, int]] = []
    if "%" not in text:
        return spans
    masked = separator_end = -1
    for part in _ENCODED_PART_RE.finditer(text):
        start = part.start()
        if start < masked:
            continue
        if part["separator"]:
            separator_end = part.end() if part[0][0] == "%" else -1
            continue
        if part["colon"]:
            # The name first: an open string runs to the end of the text, once per key.
            if not DENY_KEY_PATTERN.search(_decode_fully(part["name"])):
                continue
            value = _ENCODED_JSON_VALUE_RE.match(text, part.end())
            if value is not None:
                masked = value.end()
                spans.append(value.span())
            continue
        if not part["equals"] or (part["equals"] == "=" and start != separator_end):
            continue
        name = _decode_fully(part["name"])
        in_url = start == separator_end or text.endswith(
            ("?", "&", ";", "#", r"\u0026"), 0, start
        )
        if name.endswith("]"):
            secret = _nested_name_is_secret(name)
        else:
            secret = _names_a_secret(name) if in_url else bool(DENY_KEY_PATTERN.search(name))
        if not secret:
            continue
        if flat_name(name).lower() == "code":
            own = _ENCODED_VALUE_RE.match(text, part.end())
            if own is None or len(_decode_fully(own[0])) < CODE_MIN_CHARS:
                continue
        value = _NESTED_VALUE_RE.match(text, part.end())
        if value is not None:
            masked = value.end()
            spans.append(value.span())
    return spans


def _mask_spans(text: str, spans: list[tuple[int, int]]) -> str:
    """*text* with each of *spans* replaced; those that overlap or touch, by one mark."""
    pieces: list[str] = []
    done = 0
    masked = -1
    for start, end in sorted(spans):
        if start > masked:
            pieces += [text[done:start], REDACTED]
        masked = max(masked, end)
        done = masked
    return "".join(pieces) + text[done:]


def _arrow_value_spans(text: str, spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """*spans* of values after an arrow, where the type a PHP dump writes is not the value."""
    out: list[tuple[int, int]] = []
    masked = -1
    for start, end in spans:
        # Inside quotes the same words are a part of the value: PHP writes them before the quote.
        # Both are masked then, because a dump in the same quotes ends that value too early.
        quoted = text[start - 1 : start] in ("'", '"')
        dumped = _PHP_STRING_RE.match(text, start)
        if dumped is None or quoted:
            out.append((start, end))
        if dumped is not None and dumped.end() > masked:
            masked = _structure_end(text, dumped.end(), dumped["quote"])
            out.append((dumped.end(), masked))
    return out


def _named_spans(text: str) -> list[tuple[int, int]]:
    """Where the values are that a key, a parameter or a URL names as secret."""
    spans: list[tuple[int, int]] = []
    arrows: list[tuple[int, int]] = []
    for found in _LINE_SECRET_RE.finditer(text):
        rest = _ARROW_REST_RE.match(text, found.end(2))
        start = rest.end() if rest else found.end(2)
        if start < found.end():
            (arrows if rest else spans).append((start, found.end()))
    spans += _arrow_value_spans(text, arrows)
    # Apart, so that ``abctoken== password: x`` is read both ways and hides no name.
    arrows = [(m.end(2), m.end()) for m in _ARROW_SECRET_RE.finditer(text)]
    spans += _arrow_value_spans(text, arrows)
    # Apart for the same reason: the quote may end a string, and a name may follow it.
    arrows = [
        m.span(m.lastindex or 0)
        for pattern in (
            _SPACED_SECRET_RE,
            _DELIMITED_SECRET_RE,
            _PASSWORD_SEMICOLON_RE,
            _ONE_WORD_SEMICOLON_RE,
            _APOSTROPHE_QUOTED_RE,
        )
        for m in pattern.finditer(text)
    ]
    spans += _arrow_value_spans(text, arrows)
    spans += [m.span(1) for m in _SHORT_FIRST_WORD_RE.finditer(text)]
    spans += [m.span(1) for m in _HEADER_ARROW_RE.finditer(text)]
    spans += _secret_structure_spans(text) + _encoded_parameter_spans(text)
    return spans + _encoded_url_password_spans(text) + _url_password_spans(text)


def _mask_scheme_credentials(line: str) -> str:
    """*line* with the credential after each ``Bearer`` and ``Basic`` masked.

    That word may be the name of a key or a flag (``Bearer password: x``). Masking it alone
    would leave its value in clear, with nothing left to name it, so the value is masked with
    it. The word may also be a token that ends as a key does (``Bearer abctoken= password: x``)
    and would take the next name for its value. So the names are looked for in the line as it
    is and with each credential blanked out, at the same length.
    """
    credentials: list[tuple[int, int]] = []
    for scheme in (_BEARER_RE, _BASIC_RE):
        found, done = scheme.search(line), 0
        while found is not None:
            # A credential may end in the next ``Bearer``; before a ``=`` that is a key.
            if found.start() >= done or line[found.end(1)] != "=":
                credentials.append((found.end(1), found.end()))
                done = found.end()
            found = scheme.search(line, found.end(1))
    if not credentials:
        return line
    pieces: list[str] = []
    done = 0
    for start, end in sorted(credentials):
        pieces += (line[done:start], "[", "x" * (end - start - 2), "]")
        done = end
    named, others = (
        {
            *_named_spans(text),
            *((max(m.end(1), m.end(2)), m.end()) for m in _FLAG_VALUE_RE.finditer(text)),
            *((m.end(1), m.end()) for m in _CLI_USER_PASSWORD_RE.finditer(text)),
            *_nested_spans(text, _NESTED_PARAM_RE),
            *_nested_spans(text, _ENCODED_NESTED_RE),
            *_nested_spans(text, _BODY_NAME_RE, _opens_a_form_body),
        }
        for text in (line, "".join(pieces) + line[done:])
    )
    if named <= others:  # No credential names a value: the rules after this one find them all.
        return _mask_spans(line, credentials)
    return _mask_spans(line, [*credentials, *named, *others])


#: What ends a line here, as for every rule that stops at the end of one.
_LINE_BREAK_RE: Final = re.compile(r"(\r\n|\r|\n)")


def _holds_split_key(line: str) -> bool:
    """Whether *line* holds a split ``sk-`` key, as it is written or as it is read."""
    if _SPLIT_KEY_LINE_RE.search(line):
        return True
    read = without_unseen(line)
    return read != line and _SPLIT_KEY_LINE_RE.search(read) is not None


def _without_split_key_lines(text: str, mask: Callable[[str], str]) -> str:
    """*mask* over *text*, with every line that holds a split ``sk-`` key replaced whole (v30).

    Such a key can run into the name or the value that another rule goes by, so nothing of
    its line is shown. A name on such a line may stand for a value on the next one, and the
    key rule may take that name. So *mask* reads all of *text*, as it is and with a space for
    each apostrophe of such a key, and a line on which the two differ is replaced too. Where
    a rule has joined lines, they cannot be told apart and nothing is shown.
    """
    parts = _LINE_BREAK_RE.split(text)  # the lines, with the breaks between them
    if not any(map(_holds_split_key, parts[::2])):
        return mask(text)
    if len(parts) == 1:
        return REDACTED
    # The key blocks go first: that rule alone may change how many lines there are.
    blocks = redact_private_key_blocks(text)
    parts = _LINE_BREAK_RE.split(blocks)
    shown = _LINE_BREAK_RE.split(mask(blocks))
    spaced = _SPLIT_KEY_RE.sub(lambda m: m[0].replace("'", " "), blocks)
    other = _LINE_BREAK_RE.split(mask(spaced))
    if not len(parts) == len(shown) == len(other):
        return REDACTED
    for at in range(0, len(parts), 2):
        if shown[at] != other[at] or _holds_split_key(parts[at]):
            shown[at] = REDACTED
    return "".join(shown)


#: Ruleset v32: the capture side's own rules for a password given to ``curl``, ``mysql`` or
#: ``sshpass``, cookies in a header, given to ``curl -b`` or held as data, a ``.pgpass`` line and
#: an npmrc ``_auth``. The line rules above read other spellings.
_COMMAND_RULES = tuple(
    rule
    for rule in _RULES
    if rule["id"]
    in (
        "curl-user-password", "mysql-password", "sshpass-password", "curl-cookie", "cookie-jar",
        "cookie-header", "pgpass-line", "npmrc-auth",
    )
)


def _command_spans(text: str) -> list[tuple[int, int]]:
    return [
        (start, start + len(secret))
        for rule in _COMMAND_RULES
        for m in rule["pattern"].finditer(text)
        for start, secret in _secret_spans(rule, m)
    ]


def redact_line(line: str) -> str:
    """:func:`_redact_line_as_it_stands`, also over *line* as it is read (ruleset v25), and the
    password of an ``auth:`` pair (v27, :func:`_with_auth_pairs`). A line that holds a split
    ``sk-`` key is replaced whole (v30, :func:`_without_split_key_lines`)."""
    return _without_split_key_lines(
        line,
        lambda text: _with_auth_pairs(
            text, lambda seen: mask_as_read(seen, _redact_line_as_it_stands)
        ),
    )


def _redact_line_as_it_stands(line: str) -> str:
    """:func:`_redact_line_by_the_rules`, also with ``\\/`` read as ``/`` (ruleset v26).

    JSON and PHP write a slash that way, and no rule reads ``scheme:\\/\\/`` as a URL.
    The line is read both ways, as the capture side does
    (:func:`~novafabric.capture._control_sequences.views`), and it keeps its spelling
    unless the second reading finds something. Where each reading finds what the other
    does not, only their common start and end are kept.
    """
    shown = _redact_line_by_the_rules(line)
    if "\\/" not in line:
        return shown
    plain = View(line, slashes=True).text
    read = _redact_line_by_the_rules(plain)
    if read == plain:
        return shown
    if shown == line or View(shown, slashes=True).text == read:
        return read
    shown = View(shown, slashes=True).text
    start = len(commonprefix([shown, read]))
    most = min(len(shown), len(read)) - start  # the two ends do not overlap
    end = min(len(commonprefix([shown[::-1], read[::-1]])), most)
    return read[:start] + REDACTED + read[len(read) - end :]


def _redact_line_by_the_rules(line: str) -> str:
    """Redact secrets in a free-text *line*, key-driven then value-driven.

    Ruleset v2 (key-driven): whenever a key containing one of the deny
    fragments (token/secret/password/key/dsn/credential) is followed by
    ``=`` or ``:`` and a value, the value is replaced by :data:`REDACTED`.
    The key itself is kept so the line stays diagnosable.

    Ruleset v3 (value-driven): any remaining substring matching a known
    credential shape (:data:`_VALUE_SECRET_PATTERNS`) is replaced too, so a
    bare token in prose is caught even when nothing names it as a secret.
    Applied second, because the key-driven pass leaves ``[REDACTED]`` behind
    and there is then nothing left for the value pass to match.

    Ruleset v4: a URL's userinfo password (``scheme://user:password@host``).

    Ruleset v5: a PEM private-key body, the whole value of an ``Authorization``
    or cookie header, ``Bearer <token>``, ``Basic <base64>``, a JSON Web Token,
    signature and token parameters in a URL query, and the password of
    ``curl -u user:password``. Ruleset v6: the ``ticket`` query parameter. Ruleset v8:
    a quoted value under a secret-like key is redacted to its closing quote. Ruleset v9:
    the value after a secret flag and the path of a webhook URL. The header rule
    runs before the key-driven rule, which would otherwise redact only the
    scheme word (``Bearer``) and keep the credential after it. Ruleset v14: a
    percent-encoded secret parameter name is written out first, and a nested one
    (``user[password]=``) is redacted by its innermost name. Ruleset v16: the passwords
    of URLs and the values of secret-like keys are found in the same text and masked
    together, because either may start inside the other (``dsn: postgresql://u:a'b@h``,
    ``postgresql://h:5432/x?pwd=a@b``) and would leave the rest of it in clear. Ruleset
    v17: a nested parameter that opens a form body. Ruleset v19: a secret parameter in a
    percent-encoded URL, found and masked together with those of v16 for the same reason.
    Ruleset v20: the same for percent-encoded JSON and for the password of such a URL, and
    for a list, an object or an escaped string under a secret-like key. The
    word after ``Bearer`` or ``Basic`` is masked together with the value it names, if any.
    Ruleset v22: a split ``sk-`` key, a quoted value that starts with ``;`` or ``,``, and the
    header and flag rules right after a written escape. The callers replace the whole line of
    such a key (:func:`_without_split_key_lines`).
    """
    # First, on the line as it came: a rule below that masked one word of a quoted
    # password or of a list of cookies would leave the command rules nothing to read.
    line = _mask_spans(line, _command_spans(line))
    line = _mask_key_blocks(line)
    line = decode_parameter_names(line, _names_a_secret)
    line = _HEADER_SECRET_RE.sub(lambda m: f"{m.group(1)}{m.group(2) or ''}{REDACTED}", line)
    line = _SPLIT_KEY_RE.sub(REDACTED, line)
    line = _mask_scheme_credentials(line)
    line = _QUERY_SECRET_RE.sub(lambda m: f"{m.group(1)}{REDACTED}", line)
    line = _mask_spans(line, _nested_spans(line, _NESTED_PARAM_RE))
    line = _mask_spans(line, _nested_spans(line, _ENCODED_NESTED_RE))
    line = _mask_spans(line, _nested_spans(line, _BODY_NAME_RE, _opens_a_form_body))
    line = _CLI_USER_PASSWORD_RE.sub(lambda m: f"{m.group(1)}{REDACTED}", line)
    line = _FLAG_VALUE_RE.sub(lambda m: f"{m.group(1)}{m.group(2) or ''}{REDACTED}", line)
    line = _mask_spans(line, _named_spans(line))
    line = _WEBHOOK_URL_RE.sub(lambda m: f"{m.group(1)}{REDACTED}", line)
    line = _URL_USERINFO_RE.sub(lambda m: f"{m.group(1)}{REDACTED}@", line)
    line = _URL_TOKEN_RE.sub(lambda m: f"{m.group(1)}{REDACTED}@", line)
    line = _JWT_RE.sub(REDACTED, line)
    return _VALUE_SECRET_RE.sub(REDACTED, line)


def mask_record_text(text: str, *, cut: bool = False) -> str:
    """:func:`_mask_record_text`, and the password of an ``auth:`` pair (v27,
    :func:`_with_auth_pairs`). A line that holds a split ``sk-`` key is replaced whole (v30,
    :func:`_without_split_key_lines`). With such a key and a character that shows nothing,
    the whole record is replaced: its two readings cannot be lined up. *cut* says that *text*
    was cut off.
    """
    if without_unseen(text) != text and any(map(_holds_split_key, _LINE_BREAK_RE.split(text))):
        return REDACTED
    return _without_split_key_lines(
        text, lambda whole: _with_auth_pairs(whole, lambda seen: _mask_record_text(seen, cut))
    )


def _mask_record_text(text: str, cut: bool) -> str:
    """*text* for a record that is kept for good, such as an audit log.

    It shows nothing that :func:`redact_line` masks, and masks more: every place a rule
    finds in *text* itself, so that no rule reads what another has masked, the URL
    passwords of :func:`~novafabric._dsn.url_credential_spans` and the values of
    :func:`~novafabric._dsn.password_keyword_spans`. A text is also read without the
    characters that print as nothing. *cut* says that *text* was cut off.
    """
    visible = without_unseen(text)
    if visible == text:
        return _mask_record_line(text, cut)
    as_written, as_read = _mask_record_line(text, cut), _mask_record_line(visible, cut)
    if as_read == visible:
        return as_written
    if as_written == text or without_unseen(as_written) == as_read:
        return as_read
    return REDACTED  # each way of reading it finds something the other does not


def _mask_record_line(text: str, cut: bool) -> str:
    """:func:`redact_line` of *text* and of *text* with the further finds masked, combined.

    Each of the two can miss what the other finds. Where they differ, only their common
    start and common end are kept, with one mark between: whatever either of them masks
    is not shown.
    """
    theirs = _redact_line_as_it_stands(text)
    written_out = decode_parameter_names(text, _names_a_secret)  # nothing is masked yet
    spans = _record_spans(written_out, cut)
    if not spans:
        return theirs
    ours = _redact_line_as_it_stands(_mask_spans(written_out, spans))
    if ours == theirs:
        return theirs
    start = len(commonprefix([ours, theirs]))
    most = min(len(ours), len(theirs)) - start  # the two ends do not overlap
    end = min(len(commonprefix([ours[::-1], theirs[::-1]])), most)
    return ours[:start] + REDACTED + ours[len(ours) - end :]


def _record_spans(text: str, cut: bool) -> list[tuple[int, int]]:
    """Where the rules find secrets, each reading *text* itself."""
    spans = [
        *url_credential_spans(text, cut=cut),
        *password_keyword_spans(text, cut=cut),
        *_named_spans(text),
        *_nested_spans(text, _NESTED_PARAM_RE),
        *_nested_spans(text, _ENCODED_NESTED_RE),
        *_nested_spans(text, _BODY_NAME_RE, _opens_a_form_body),
    ]
    spans += [
        (m.end(2) if m.group(2) else m.end(1), m.end()) for m in _HEADER_SECRET_RE.finditer(text)
    ]
    for after_group in (
        _BEARER_RE,
        _BASIC_RE,
        _QUERY_SECRET_RE,
        _CLI_USER_PASSWORD_RE,
        _WEBHOOK_URL_RE,
    ):
        spans += [(m.end(1), m.end()) for m in after_group.finditer(text)]
    spans += _flag_value_spans(text)
    spans += _command_spans(text)
    for named in (_RECORD_FLAG_VALUE_RE, _BARE_PASSWORD_RE):
        spans += [m.span(m.lastindex) for m in named.finditer(text) if m.lastindex]
    for before_at in (_URL_USERINFO_RE, _URL_TOKEN_RE):
        spans += [(m.end(1), m.end() - 1) for m in before_at.finditer(text)]
    for whole in (_JWT_RE, _VALUE_SECRET_RE, _SPLIT_KEY_RE, _PEM_ORPHAN_BODY_RE):
        spans += [m.span() for m in whole.finditer(text)]
    spans += [
        (m.end(1), m.start(3) if m.group(3) else m.end()) for m in _PEM_BLOCK_RE.finditer(text)
    ]
    return [(start, end) for start, end in spans if end > start]


def _flag_value_spans(text: str) -> list[tuple[int, int]]:
    """The value after each secret flag, also a flag inside the value of the one before.

    An apostrophe before a name and its separator takes them into a value, so one value can
    run over every flag that follows (``x'--token y``). Where a value ends from a place is
    worked out once, so that the time follows the length of *text*.
    """
    spans: list[tuple[int, int]] = []
    #: From the start of a piece of a bare value: where the value ends, and its length, to 4.
    ends: dict[int, tuple[int, int]] = {}
    for flag in _SECRET_FLAG_RE.finditer(text):
        gap = _FLAG_GAP_RE.match(text, flag.start())
        if gap is None:
            continue
        start = gap.end()
        if quoted := _QUOTED_VALUE_RE.match(text, start):
            spans.append((quoted.end(1), quoted.end()))
            continue
        if text.startswith(("-", "[", "<", '"', "'"), start):
            continue
        walked: list[tuple[int, int]] = []
        at = start
        while at not in ends and (piece := _VALUE_PIECE_RE.match(text, at)):
            # A run counts its characters. An apostrophe with what it takes is enough on its
            # own: the pattern tries shorter readings of it to reach four, and the longest
            # one, masked here, covers them.
            walked.append((at, 4 if text[at] == "'" else piece.end() - at))
            at = piece.end()
        end, length = ends.get(at, (at, 0))
        for at, more in reversed(walked):
            length = min(length + more, 4)
            ends[at] = (end, length)
        if length >= 4:
            spans.append((start, end))
    return spans


def redact_private_key_blocks(text: str) -> str:
    """:func:`_mask_key_blocks`, also over *text* as it is read (ruleset v25)."""
    return mask_as_read(text, _mask_key_blocks)


def _mask_key_blocks(text: str) -> str:
    """Replace the body of every PEM private-key block in *text* (ruleset v5).

    Works on multi-line text, so callers that redact line by line (the log
    collector) run it over the whole text first: one line of a key body on its
    own looks like any other base64 and no line rule can recognise it.
    """
    text = _PEM_ORPHAN_BODY_RE.sub(f"{REDACTED}\n", text)
    text = _PEM_BLOCK_RE.sub(
        lambda m: f"{m.group(1)}\n{REDACTED}\n{m.group(3) or ''}".rstrip("\n"), text
    )
    return _redact_body_before_end(text)


#: An END line written by a logger, so after a timestamp or level prefix.
_PEM_END_MARK_RE = re.compile(r"-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----")


def _has_prefixed_pem_end(line: str) -> bool:
    """Whether an END marker of *line* has something other than space before it."""
    first = len(line) - len(line.lstrip())
    return _PEM_END_MARK_RE.search(line, first + 1) is not None

#: The last whitespace-separated token of a line, when it is base64.
_LAST_BASE64_TOKEN_RE = re.compile(r"(?<!\S)([A-Za-z0-9+/]+={0,2})[ \t\r]*$")

#: A base64 run that ends a line, whatever non-base64 character stands before it
#: (``key '…``, ``key=…``): the first body line joined to its message.
_JOINED_BODY_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9+/])([A-Za-z0-9+/]++={0,2})[ \t\r]*+$")

#: A key body line written by a logger is 64 base64 characters; ordinary log
#: lines rarely end in a token this long, except a hash, which is accepted
#: over-redaction right before a private-key END marker.
_MIN_PREFIXED_BODY_TOKEN = 16

#: The short last line of a body: at least 4 characters, holding a digit, ``+``,
#: ``/``, ``=`` or an upper-case letter after the first, so a log line ending in a
#: plain word ("… done") right before the END marker is not taken for one.
_LAST_BODY_LINE_TOKEN_RE = re.compile(r"[A-Za-z0-9+/](?=[A-Za-z0-9+/=]*[0-9+/=A-Z])[A-Za-z0-9+/=]*")


#: A whole line of a key body.
_BODY_LINE_RE = re.compile(r"[A-Za-z0-9+/]++={0,2}")
#: The checksum line that ends an OpenPGP armored block.
_ARMOR_CHECKSUM_RE = re.compile(r"=[A-Za-z0-9+/]{4}")
#: A token this long at the end of the line above a body is taken for its first line,
#: written after a message (``bad key: MIIEv…``).
_MIN_JOINED_BODY_TOKEN = 40


def _mask_bare_body_above(lines: list[str], end: int) -> None:
    """Mask the key body above the END line ``lines[end]`` when its lines carry no prefix
    and other text stands before it.

    Walks back over blank lines and lines that are base64 and nothing else, so a line of
    prose stops it. The line nearest END may be the short last line of the body.
    """
    body: list[int] = []
    short: int | None = None
    stop: int | None = None
    for k in range(end - 1, -1, -1):
        token = lines[k].strip()
        if not token or _ARMOR_CHECKSUM_RE.fullmatch(token):
            continue
        if _BODY_LINE_RE.fullmatch(token) is None:
            stop = k
            break
        if len(token) >= _MIN_PREFIXED_BODY_TOKEN:
            body.append(k)
        elif short is None and not body:
            short = k
        else:
            break
    if short is not None:
        token = lines[short].strip()
        # A plain word alone ("done") is left; above a body line it belongs to the body.
        if body or (len(token) >= 4 and _LAST_BODY_LINE_TOKEN_RE.fullmatch(token)):
            body.append(short)
    for k in body:
        lines[k] = lines[k].replace(lines[k].strip(), REDACTED, 1)
    if stop is not None:
        joined = _JOINED_BODY_TOKEN_RE.search(lines[stop])
        if joined is not None and len(joined.group(1)) >= _MIN_JOINED_BODY_TOKEN:
            lines[stop] = lines[stop][: joined.start(1)] + REDACTED + lines[stop][joined.end(1) :]


def _redact_body_before_end(text: str) -> str:
    """Best effort: a key body whose BEGIN line is not in *text* and that does not start
    the text: after other text (:func:`_mask_bare_body_above`), or with a log prefix on
    each line (``2026-12-01 INFO MIIEv…``).

    For prefixed lines it walks back from each prefixed END line and replaces the trailing base64
    token of the lines above it. The line right before END may hold the short
    last line of the body (:data:`_LAST_BODY_LINE_TOKEN_RE`); every line above
    that needs a token of at least
    :data:`_MIN_PREFIXED_BODY_TOKEN` characters, so ordinary log lines ending in
    a short word stop the walk. A line already reduced to ``[REDACTED]`` stops it
    too, so a block the rules above handled is not walked again.
    """
    if "PRIVATE KEY" not in text or "-----END " not in text:
        return text
    lines = text.split("\n")
    for end in range(len(lines)):
        if _PEM_END_MARK_RE.match(lines[end].lstrip()):
            _mask_bare_body_above(lines, end)
            continue
        if not _has_prefixed_pem_end(lines[end]):
            continue
        for k in range(end - 1, -1, -1):
            match = _LAST_BASE64_TOKEN_RE.search(lines[k])
            if match is None:
                break
            token = match.group(1)
            if k < end - 1 and len(token) < _MIN_PREFIXED_BODY_TOKEN:
                break
            if k == end - 1 and (len(token) < 4 or not _LAST_BODY_LINE_TOKEN_RE.fullmatch(token)):
                break
            lines[k] = lines[k][: match.start(1)] + REDACTED + lines[k][match.end(1) :]
    return "\n".join(lines)

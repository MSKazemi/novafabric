from __future__ import annotations

import bisect
import codecs
import functools
import hashlib
import heapq
import hmac
import io
import itertools
import json
import logging
import os
import re
import shlex
import stat
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, NamedTuple

from novafabric._capsule_fs import (
    CapsuleEntryError,
    open_capsule_file,
    remove_capsule_file,
    replace_capsule_file,
    writable_folder,
)
from novafabric._json_depth import check_nesting
from novafabric.capture._control_sequences import (
    SEQUENCE_PATTERN,
    View,
    has_sequence,
    sequence_limit,
    strip_sequences,
    views,
)
from novafabric.capture._redaction_limit import (
    StagedRedaction,
    UnreadableFolderError,
    checkpoint,
)
from novafabric.capture._shell_words import (
    BACKTICKS,
    BRACED,
    SUBSTITUTION,
    VARIABLE,
    ShellWord,
    read_shell_word,
)
from novafabric.capture._structured_redaction import keep_structure
from novafabric.capture._ulid import new_ulid
from novafabric.capture._url_params import (
    CODE_MIN_CHARS,
    NESTED_CREDENTIAL_PARAMS,
    RECORDED_CREDENTIAL_PARAMS,
)

logger = logging.getLogger(__name__)

PACK_NAME = "gitleaks-core-v0"
# 0.5.0: digest/UUID false-positive guards (ADR-0261).
# 0.6.0: real key formats matched in full -- OpenAI project/service/admin keys
#        (`sk-proj-` etc., previously not matched at all), Anthropic keys longer
#        than 87 chars (previously masked with the tail left in clear), Langfuse
#        secret keys (`sk-lf-`; only the public `pk-lf-` matched before).
# 0.7.0: AWS and GitHub credentials, which ADR-0009 names (gitleaks) but the pack
#        never carried -- `aws-access-key-id` (AKIA/ASIA/ABIA/ACCA/A3T*),
#        `aws-secret-access-key` (only when anchored by its key name; the value
#        alone is an unprefixed 40-char run), `github-token` (ghp_/gho_/ghu_/
#        ghs_/ghr_) and `github-fine-grained-pat` (github_pat_).
# 0.7.1: no new rule; matching in serialized streams and in structures.
# 0.8.0: `url-password`, the password of a ``scheme://user:password@host`` URL.
# 0.8.1: no new rule; matching across terminal control sequences.
# 0.9.0: `private-key` (PEM body), `jwt`, `bearer-token`, `slack-token`,
#        `google-api-key`, `gitlab-token`, `stripe-live-key`, `url-access-token`.
# 0.9.1: no new rule; `mistral-api-key` leaves a 32-letter exception class name.
# 0.10.0: `url-token-userinfo`, a token alone in an http(s) URL (`https://<token>@host`).
# 0.11.0: `groq-api-key` (`gsk_`) and `perplexity-api-key` (`pplx-`).
# 0.12.0: `url-credential`, a credential query parameter in any text (`?api-key=`).
# 0.12.1: no new rule; `url-password` takes an unescaped `/`, `?` or `#` in the password
#        of a PostgreSQL, MySQL or MariaDB URL.
# 0.12.2: no new rule; `url-credential` reads a nested parameter by its innermost name
#        (`?user[password]=`), also with percent-encoded brackets.
# 0.12.3: no new rule; `url-credential` reads more password, token and key names
#        (`passwd`, `password_confirmation`, `session_token`, `secret_key`, ...) and
#        `x-goog-credential`.
# 0.12.4: no new rule; `aws-secret-access-key` reads any mix of the characters that can
#        stand between the key name and the value (`${NAME:-value}`, `name,value`), and a
#        line break or tab between them in a JSON line.
# 0.12.5: no new rule; `aws-secret-access-key` also reads `>`, `|`, a backtick and `*` there
#        (XML, `=>`, Markdown), and `\u003e`, `\u003d` and the like in a JSON line.
#        In a binary file it and `private-key` also read several lines. `private-key`
#        reads a body with an escaped `/` in its first 16 characters.
# 0.13.0: `together-prefixed-key` (`tgp_v1_`, `tgo_v1_`), the keys Together issues now.
# 0.13.1: no new rule; `url-password` takes an unescaped `/`, `?` or `#` in the password
#        of any URL but a web or ssh one (`redis://`, `mongodb://`, `amqp://`, `nats://`).
# 0.13.2: no new rule; `url-password` also takes a password that starts like a port
#        (`redis://:123/…@h`) and an unescaped `/`, `?` or `#` in a web URL, where what
#        follows the `@` shows a login. It leaves `name:tag/path@ref` references and the
#        placeholder of a port (`$PORT`, `{{port}}`, `%(port)s`) readable.
# 0.14.0: `named-secret-value`, a value of unknown shape directly after a name such as
#        `api_key=`, `password:` or `client_secret=` in plain text. `url-credential` and
#        `url-access-token` read a name with an index (`key[]=`) or percent-encoded letters
#        (`k%65y=`), or after a `;` (`?a=1;key=`); `url-credential` also reads `auth=`.
# 0.14.1: no new rule; the provider-key rules that go by a prefix (AWS key ids, GitHub, JWT,
#        Slack, Google, GitLab, Stripe) read a key right after a percent escape (`%2FAKIA…`,
#        encoded up to three times) or a `\xNN` escape.
# 0.15.0: `encoded-url-credential` and `encoded-url-password`, the same two things in a URL
#        whose own punctuation is percent-encoded, up to three times (`?next=%2Fcb%26token%3D…`,
#        `postgresql%3A%2F%2Fuser%3A…%40host`), or only a part of it (`?token[]%3D…`,
#        `https://user:…%40host`). A known key in a URL has the same name in a structure
#        as in the stored line.
# 0.15.1: no new rule; the rules named under 0.14.1 and `bearer-token` read a key right after
#        any escape of a Python, C, JSON or shell string (`\0`, `\v`, `\012`, `\U0001f511`,
#        `\\n`) and after a colour code written as one (`\033[0m`, `\x1b[0m`, `\e[0m`).
#        `bearer-token` leaves `Bearer x2_password="…"` to `named-secret-value`.
# 0.15.2: no new rule; `named-secret-value` also reads a value after an arrow, `:=` or `==`
#        (`:password => "…"`, `token := "…"`), and one in a PHP dump
#        (`["password"]=> string(15) "…"`, `[password] => …`).
# 0.15.3: no new rule; `named-secret-value` also reads the rest of a value whose start another
#        rule took (`password=<hex>-<rest>`), and `bearer-token` the parts after a `:`
#        (`Bearer <id>:<secret>`).
# 0.15.4: `password-field`, the value under a quoted key that ends in `password`, `passwd`
#        or `passphrase`, in JSON text and in a structure. `named-secret-value` also reads a
#        value joined to its name by `_` when it starts with 16 hex digits or more and goes on
#        after `-` or `:` (`password_<hex>-<secret>`), as a flattened key name is written.
#        `aws-secret-access-key` reads the value of a pair that names it:
#        `{"name": "AWS_SECRET_ACCESS_KEY", "value": …}`.
# 0.15.5: no new rule; `password-field` and `named-secret-value` go on over a character of a
#        value written as `\\uXXXX` (`\\u00e9`) or `\\/`, and `named-secret-value` over one
#        that is not ASCII as it stands. `\\u0026` is `&`: the value under a password key goes
#        over it, and a value after a name ends there, as at a plain `&`. The URL rules and
#        `bearer-token` also read `\\/` as `/`.
# 0.15.6: two new rules, which leave the older ones as they were: `credential-field`, the value
#        under a quoted key such as `accessToken` or `client_secret`, and
#        `split-bearer-token`, a `Bearer` token with an apostrophe inside it.
# 0.15.7: one new rule, `split-api-key`, an `sk-` key with an apostrophe inside it.
# 0.15.8: one new rule, `api-key-field`, the value under a quoted key such as `api_key` or
#        `apiKey`. A log or a text document with a few bytes that are not text, and no key in
#        it, is also read by the rules that go by a name (see :func:`_holds_named_text`).
# 0.15.9: no new rule; `private-key` reads a further line of a key only where no value can
#        follow on it, or where it starts with 40 base64 characters or more. A name, a JWT or
#        a prefixed token after a key that was cut off is left to its own rule.
# 0.15.10: no new rule; a named value and a quoted key's value are read after up to 64 spaces
# or tabs on each side of the separator, not only 4.
# 0.15.11: only new rules, for formats the older ones did not reach, which stay as they were:
# `langsmith-api-key` (lsv2_pt_, lsv2_sk_, lsv2_tr_; `langsmith-key` reads only the ended
# ls__ form), `github-app-installation-token` (ghs_<app id>_<JSON Web Token>), more prefixed
# vendor keys, `telegram-bot-token` and `webhook-url-secret` (the path of a URL),
# `basic-auth-header`, `cookie-header`, a password given to `curl` or `mysql`, a `.pgpass` line,
# `env-secret-value` (`…_PASS`, `…_PWD`, `SIGNING_KEY`, `AccountKey`), `docker-auth`, `npmrc-auth`,
# `curl-cookie` (`curl -b`), `cookie-jar` (`cookies={…}`, a JSON cookie list), `sshpass-password`.
PACK_VERSION = "0.15.11"
#                        0.4.0: + novafabric-webhook-secret (nvwh_, ADR-0205)

# A rule that must not start inside a longer token is bounded on the left. In a
# serialized stream the character before a key may be the letter or hex digit of an
# escape sequence (`...:\nghp_...`), which is not part of any token.
# Nor is the end of a terminal colour code (`ESC[32m`), raw or JSON-escaped; a
# look-behind has a fixed width, hence one per parameter length.
_AFTER_ESCAPE = "|".join(
    [r"(?<=(?<!\\)\\[bfnrt])", r"(?<=(?<!\\)\\\\\\[bfnrt])", r"(?<=\\u[0-9a-fA-F]{4})"]
    + [
        rf"(?<={esc}\[[0-9;]{{{width}}}m)"
        for esc in (r"\x1b", r"\\u001[bB]")
        for width in range(12)
    ]
)


# A percent escape (`%2F`), itself encoded up to twice more, any escape of a string (`\x00`,
# `\0`, `\012`, `\v`, `\U0001f511`), also of a string inside a string, or a colour code
# written as one. Only for a rule with a prefix of its own: encoded text is full of ids and
# digests right after a `%2F` or `%3A`, and the rules that go by shape alone would mask them.
_AFTER_ANY_ESCAPE = "|".join(
    [rf"(?<={start}[0-9a-fA-F]{{2}})" for start in ("%", "%25", "%2525", r"\\x")]
    + [r"(?<=\\[abfnrtv])", r"(?<=\\U[0-9a-fA-F]{8})"]
    + [rf"(?<=\\[0-7]{{{digits}}})" for digits in (1, 2, 3)]
    + [
        rf"(?<={esc}\[[0-9;]{{{width}}}m)"
        for esc in (r"\\x1[bB]", r"\\033", r"\\33", r"\\e")
        for width in range(12)
    ]
)


def _not_inside(token_class: str) -> str:
    return f"(?:(?<!{token_class})|{_AFTER_ESCAPE})"


def _guarded(start: str, token_class: str, body: str) -> re.Pattern[str]:
    """*body* bounded on the left, tried only where *start* matches.

    *start* must be something every match of *body* begins with, so it changes no
    match. Without it the look-behinds of the boundary are tried at every position of
    a capsule, which was most of the time a scan took.
    """
    return re.compile(f"(?={start})" + _not_inside(token_class) + body)


def _prefixed(prefix: str, token_class: str, body: str) -> re.Pattern[str]:
    """:func:`_guarded` for a key known by its *prefix*, also right after any escape."""
    return re.compile(f"(?={prefix})(?:{_not_inside(token_class)}|{_AFTER_ANY_ESCAPE}){body}")


# Where control sequences were removed, a word may have been joined to the token,
# so there a removal is a boundary too. A rule with a boundary carries what is
# needed to check that: ``token`` (character class, length) of a fixed-length
# token, or ``body``, the pattern without the boundary.
_AWS_KEY_ID = r"(?:A3T[A-Z0-9]|AKIA|ASIA|ABIA|ACCA)[A-Z2-7]{16}"
# The gap between the key name and the value is bounded and possessive: a longer one
# is not matched here but refused (``_aws_long_gap``), and a quantifier that cannot
# give characters back is linear however many whitespace characters follow a name.
_GAP_MAX = 4096
#: One character that can stand between a key name and its value: `name=value`,
#: `name => value`, `<name>value`, and a Markdown table, code span or bold name.
_GAP_CHAR = r"[\s\\\"'`:=,\-|>*]"
#: The same written as an escape. JSON encoders of some languages write `>`, `=` and the
#: quotes this way.
_GAP_UNICODE = r"\\u00(?:0[9aAdD]|2[27]|3[dDeE])"
_AWS_NAME = r"(?i:(?:aws[_-]?)?secret[_-]?access[_-]?key|aws[_-]?secret[_-]?key)"
#: The word of a `value` field after a field that holds the key name: `"name": …, "value": …`
#: (JSON) and `name: …` / `value: …` (YAML). The colon must follow, so that no value that
#: starts with the word is taken for it.
_GAP_VALUE_KEY = (
    r"(?:(?<=[\s\"'{,])|(?<=\\[nrt]))[vV]alue(?=(?:\\*+[\"'])?[ \t]{0,4}+:)"
)
# A look-ahead first, as in :func:`_guarded`: every name starts with one of the two.
_AWS_SECRET = (
    r"(?=(?i:[as]))" + _AWS_NAME
    # Any mix of them, so that no order hides the value: also `${NAME:-value}`,
    # `"name", "value"` (JSON) and `- name` / `- value` (YAML). Hyphens alone are no
    # gap: they join the words of one identifier (`aws-secret-access-key-<commit>`). In a
    # JSON line a line break is written `\n`; its letter is the value's own when just 39
    # characters follow it.
    + r"(?!-++[A-Za-z0-9/+])"
    + r"(?:\\[nrtf](?![A-Za-z0-9/+]{39}(?![A-Za-z0-9/+=]))"
    + rf"|{_GAP_UNICODE}|{_GAP_CHAR}|{_GAP_VALUE_KEY}){{1,{_GAP_MAX}}}+"
    r"([A-Za-z0-9/+]{40})"
)
# A name followed by more than ``_GAP_MAX`` characters that could only be the gap
# (``_GAP_CHAR``, also escaped, and control sequences): the value after it is not
# looked for, it is refused with the gap and the word after it. The two patterns
# together leave no gap of these characters that keeps a value in clear, other than up
# to ``_GAP_MAX`` hyphens and nothing else. It reads the name and the word
# after the gap the way the pattern does in the view: a control sequence may sit
# between any two characters.
_SEQ = rf"(?:{SEQUENCE_PATTERN})*"
# one run of sequences on each side of the separator, never two runs in a row (ambiguous)
_SEP = rf"{_SEQ}(?:[_-]{_SEQ})?"


def _word(word: str) -> str:
    """*word* in any case, with sequences allowed between its letters."""
    return _SEQ.join(f"[{c.lower()}{c.upper()}]" for c in word)


_AWS_NAME_RAW = (
    rf"(?:(?:{_word('aws')}{_SEP})?{_word('secret')}{_SEP}{_word('access')}{_SEP}{_word('key')}"
    rf"|{_word('aws')}{_SEP}{_word('secret')}{_SEP}{_word('key')})"
)
# The look-ahead makes it four times faster: this search reads every long text.
_AWS_NAME_PLAIN = re.compile(r"(?=[aAsS][wWeE])" + _AWS_NAME)


@functools.cache
def _aws_long_gap() -> re.Pattern[str]:
    """The pattern above. Compiling its 80,000 characters takes longer than importing
    the rest of the package's capture code, and few processes meet a text that needs it."""
    return re.compile(
        r"(?=[aAsS])" + _AWS_NAME_RAW
        + rf"((?:{SEQUENCE_PATTERN}|\\[nrtf]|{_GAP_UNICODE}|{_GAP_CHAR}){{{_GAP_MAX + 1},}}+)"
        # The word after the gap, up to the next key name: that name, with its own gap
        # and value, is what the next match (or the pattern) reads.
        + rf"(?:(?!{_AWS_NAME_RAW})(?:{SEQUENCE_PATTERN}|\S))*"
    )


def _long_gaps(text: str) -> Iterator[re.Match[str]]:
    """Every match of :func:`_aws_long_gap` in *text*.

    None is possible in a text no longer than the gap alone, nor in one that has
    neither the key name as it is written nor a sequence that could split it.
    """
    if len(text) <= _GAP_MAX or not (has_sequence(text) or _AWS_NAME_PLAIN.search(text)):
        return iter(())
    return _aws_long_gap().finditer(text)


_AWS_SECRET_END = r"(?![A-Za-z0-9/+=])"
_GITHUB_TOKEN = r"gh[pousr]_[A-Za-z0-9]{36,}"
_GITHUB_PAT = r"github_pat_[A-Za-z0-9_]{22,}"
# The vendors state these prefixes and no length. An installation token is the app id and
# a JSON Web Token; what follows the header is taken as it comes.
_GITHUB_APP_TOKEN = r"ghs_[0-9]+_eyJ[A-Za-z0-9_\-]{8,}(?:\.[A-Za-z0-9_\-]+)*"
_LANGSMITH = r"lsv2_(?:pt|sk|tr)_[A-Za-z0-9_]{20,}"
_COHERE = r"(?![0-9a-f]{40}(?![A-Za-z0-9]))[A-Za-z0-9]{40}"
_TOGETHER = r"(?<!sha256:)(?<!outputs/)[0-9a-f]{64}"
# CamelCase words ending as an exception class name does. Letters only, so that a
# token with a digit stays a key.
_EXCEPTION_NAME = r"(?:[A-Z]+[a-z]+)++(?:(?<=Error)|(?<=Exception)|(?<=Warning))"
_MISTRAL = (
    r"(?![0-9a-f]{32}(?![A-Za-z0-9]))"
    rf"(?!{_EXCEPTION_NAME}(?![A-Za-z0-9]))"
    r"[A-Za-z0-9]{32}"
)
# A PEM private-key body. The BEGIN line must be followed by a header line or 16 base64
# characters, so prose that only names the BEGIN line is not a key. The body takes
# base64 and line breaks, raw or written, so it cannot leave the string that holds it.
_PEM_BREAK = r"(?:\s|\\++[rnt])"
_PEM_CHAR = r"(?:[A-Za-z0-9+/=]|\\++/)"
# A key printed with a short prefix on every line: a timestamp, a file name (``grep -H``,
# ``grep -Hn``), a line number (``cat -n``, ``grep -n``), a ``git diff`` ``-``, ``>``
# quoting, a ``#``, ``//``, ``*`` or ``;`` comment or a ``|`` gutter. Each is bounded. A
# number must be followed by a separator, so a body line is never taken for one; a file
# name's ``:`` must not be followed by a space, so a ``Proc-Type: 4`` header is not one.
_PEM_CLOCK = r"\d{2}:\d{2}:\d{2}(?:[.,]\d{1,9}+)?+(?:Z|[+\-]\d{2}:?+\d{2})?+"
_PEM_STAMP = rf"\[?+(?:\d{{4}}-\d{{2}}-\d{{2}}(?:[T ]{_PEM_CLOCK})?+|{_PEM_CLOCK})\]?+"
_PEM_PREFIX = (
    rf"(?:{_PEM_STAMP}"
    r"|[^\s:\"\\]{1,128}+:(?![ \t])(?:\d{1,7}+:)?+"
    r"|\d{1,7}+(?:[:|]|-(?!-)|(?=[ \t]|\\++t))"
    r"|//(?=[ \t]|\\++t)"
    r"|-(?!-)|[>|#*;])"
)
_PEM_GAP = r"(?:" + _PEM_BREAK + r"|" + _PEM_PREFIX + r")*+"
# A key that was cut off has no END line to stop at, and a name (`password`, `api_key`) or
# the start of a token (`glpat`, `xoxb`, the header of a JWT) is a run of base64 characters
# too. Taken for a line of the key, it is lost to the rule that reads the value behind it.
# So a further line counts only where no value can follow on it, or where its run is long.
_PEM_BLANK = r"(?:[ \t]|\\++t)"
_PEM_LINE_END = (
    # Blanks and colour codes. Not the backslash of a continued line: the next line is there.
    r"(?:(?!\\++[\r\n])(?:" + _PEM_BLANK + r"|" + SEQUENCE_PATTERN
    + r"|\\++33\[[0-9;]{0,32}+m))*+"
    # Punctuation that holds nothing: a bracket, a comma, the `$` of `cat -A`, a gutter.
    r"(?:\^M|[,;)\]}$|\u2502\u2503])*+" + _PEM_BLANK + r"*+"
    # The end of the line, raw or written; a quote that closes a string (not one that opens
    # a value or ends the name of a key); the END line; a truncation mark or closing tag.
    r"(?:\Z|[\r\n\f\v\x00\x85\u2028\u2029]"
    r"|\\++(?:[rnfv\r\n]|u000[aAdD]|u202[89]|x0[aAdD]|01[25]|\Z)|&#(?:1[03]|x[aAdD]);"
    r"|(?:\\*+[\"'`]|\\++u00(?:22|27|60))"
    r"(?=" + _PEM_BLANK + r"*+(?:[,;)\]}+>|<.#\"'`](?![A-Za-z0-9])|[\r\n]|\\++[rn\"'`]|\Z))"
    r"|-----|\.\.\.|\u2026|(?:<|\\++u003[cC])(?:/|br))"
)
# A run this long is a line of a key whatever follows it, unless a separator joins it to
# more, as in a JWT or another token written in parts.
_PEM_LONG_RUN = (
    r"(?:[A-Za-z0-9+/]|\\++/){40,}+={0,2}+(?![A-Za-z0-9+/=]|[._\-][A-Za-z0-9])"
)
#: Where the run that follows is a JWT, which is no key material: its own rule reads it.
_PEM_NOT_JWT = r"(?!eyJ[A-Za-z0-9_\-]++\.eyJ)"
# The next of the blank-separated parts of a key that was joined onto one line and wrapped.
_PEM_NEXT_PART = (
    r"(?:" + _PEM_LONG_RUN
    + r"|(?:[A-Za-z0-9+/]|\\++/){16,}+={0,2}+(?=" + _PEM_LINE_END
    + r"|" + _PEM_BLANK + r"++[A-Za-z0-9+/])"
    + r"|" + _PEM_CHAR + r"++(?=" + _PEM_BLANK + r"*+-----END ))"
)
_PEM_FURTHER_LINE = (
    r"(?:" + _PEM_CHAR + r"++(?=" + _PEM_LINE_END
    + r"|" + _PEM_BLANK + r"++" + _PEM_NEXT_PART + r")"
    + r"|" + _PEM_LONG_RUN + r")"
)
_PRIVATE_KEY = (
    r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----" + _PEM_GAP +
    r"((?:[A-Za-z][A-Za-z\-]{0,30}:[^\\\r\n\"]{0,200}+" + _PEM_BREAK + _PEM_GAP + r"){0,8}+"
    + _PEM_NOT_JWT
    + r"(?:[A-Za-z0-9+/]|\\++/){16}+" + _PEM_CHAR + r"*+"  # some JSON writers escape a `/`
    # A further line of the body; or, for a key joined onto one line, a long run or the
    # last one before the END line -- so words after a cut-off key are not taken.
    r"(?:(?:[ \t]|\\++t)*+(?:\r?\n|\\++[rn])" + _PEM_GAP + _PEM_FURTHER_LINE +
    r"|(?:[ \t]|\\++t)++"
    r"(?:" + _PEM_NOT_JWT + _PEM_CHAR + r"{16,}+|"
    + _PEM_CHAR + r"++(?=(?:[ \t]|\\++t)*+-----END ))"
    r")*+)"
)
# Programs that read keys (libcrypto, ssh-keygen) hold the BEGIN and END lines as plain
# strings, and a match drops a binary file. So a key on several lines of one counts only
# with a real body: one line of 40 base64 characters, and either the END line after 60 of
# them (an Ed25519 key, the shortest, has 64) or, for a key that was cut off, 300.
_PEM_END = re.compile(_PEM_GAP + r"-----END [A-Z0-9 ]{0,40}PRIVATE KEY")
_PEM_RUN = re.compile(r"[A-Za-z0-9+/]{16,}")
_PEM_LINE_MIN = 40
_PEM_MIN = 60
_PEM_MIN_WITHOUT_END = 300


def _is_key_body(body: str, text: str, end: int) -> bool:
    """Whether *body*, which ends at *end* of *text*, is long enough to be a private key."""
    runs = [len(run) for run in _PEM_RUN.findall(re.sub(r"\\+/", "/", body))]
    if max(runs, default=0) < _PEM_LINE_MIN:
        return False
    need = _PEM_MIN if _PEM_END.match(text, end) else _PEM_MIN_WITHOUT_END
    return sum(runs) >= need


_JWT = r"eyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"
_SLACK = r"(?:xox[abeoprs]|xapp)-(?=[A-Za-z\-]{0,64}+[0-9])[A-Za-z0-9\-]{10,}"
_GOOGLE = r"AIza[A-Za-z0-9_\-]{35}(?![A-Za-z0-9_\-])"
_GITLAB = (
    r"gl(?:pat|dt|rt|ptt|ft|soat|cbt|imt|oas|agent)-[A-Za-z0-9_\-]{20,}"
    r"(?:\.[0-9a-z]{2}\.[0-9a-z]{9})?"
)
_STRIPE = r"(?:sk|rk)_live_[A-Za-z0-9]{16,}"
#: What precedes a query or fragment parameter name; ``&amp;`` in HTML and XML.
_NPM = r"npm_[A-Za-z0-9]{36,}"
# Every PyPI token is a macaroon for `pypi.org` or `test.pypi.org`, so it starts `pypi-AgE`.
_PYPI = r"pypi-AgE[A-Za-z0-9_\-]{50,}"
_DATABRICKS = r"dapi[0-9a-f]{32}(?:-[0-9]{1,2})?(?![A-Za-z0-9])"
_SENDGRID = r"SG\.[A-Za-z0-9_\-]{16,}+\.[A-Za-z0-9_\-]{32,}+"
_GOOGLE_CLIENT_SECRET = r"GOCSPX-[A-Za-z0-9_\-]{20,}"
_GOOGLE_ACCESS_TOKEN = r"ya29\.[A-Za-z0-9_\-]{30,}"
_VAULT = r"hv[sb]\.[A-Za-z0-9_\-]{24,}"
_AGE_KEY = r"AGE-SECRET-KEY-1[0-9A-Z]{50,}"
_XAI = r"xai-[A-Za-z0-9]{40,}"
# A key of an OpenAI account with no project, which `openai-api-key` stops reading at `None`.
_OPENAI_USERLESS = r"sk-None-[A-Za-z0-9_\-]{20,}"
# A bot token is a number, a colon and a secret. In a Telegram Bot API URL any secret counts.
# On its own it must start with ``AA``, as in the example of
# https://core.telegram.org/bots/features, which keeps other ``number:text`` pairs.
_TELEGRAM = (
    r"((?:(?<=api\.telegram\.org/bot)|(?<=api\.telegram\.org/file/bot))"
    r"[0-9]{5,20}:[A-Za-z0-9_\-]{30,}+"
    r"|[0-9]{6,20}:AA[A-Za-z0-9_\-]{30,}+)"
)
# An incoming-webhook URL is the credential: whoever has its path can post. The host stays.
_WEBHOOK_URL = (
    r"(?:hooks\.slack(?:-gov)?\.com/(?:services|workflows|triggers)/"
    r"|discord(?:app)?\.com/api(?:/v[0-9]{1,2})?/webhooks/"
    r"|webhook\.office\.com/webhookb2/|outlook\.office(?:365)?\.com/webhook(?:b2)?/)"
    r"""([^\s"'<>?#\[\\]{16,}+)"""
)

_URL_PARAM_START = r"(?:[?&#]|\\u0026)(?:amp;)?"
#: The parameters before a ``;`` some servers read as a separator (``?a=1;key=…``). The
#: first must be a ``name=value``: ``&quot;key=`` is HTML text, not a query. It holds no
#: character a parameter starts after, so no part of a text is read from two starts, and
#: it is tried last: a credential before the ``;`` is masked first, with all that follows.
_PART = r"[^?&#;\s\"'\\<>]"
_AFTER_SEMICOLON = rf"(?:[^?&#;=\s\"'\\<>]++={_PART}*+;(?:{_PART}*+;)*?)??"
_INDEX = r"(?:\[|%5b)[0-9]*+(?:\]|%5d)"


def _parameter_names(names: Iterable[str]) -> str:
    """Any of *names* before its ``=``: plain, percent-encoded in part, or with an index.

    The encoded spelling is tried only where a ``%`` is near, so that the many other
    parameters of a text cost one alternation, not two.
    """
    plain = tuple(names)

    def encoded(char: str) -> str:
        if char.isdigit():
            return char
        codes = dict.fromkeys(f"{ord(c):02x}" for c in (char.lower(), char.upper()))
        return f"(?:{re.escape(char)}|%(?:{'|'.join(codes)}))"

    spelled = "|".join("".join(map(encoded, name)) for name in plain)
    return (
        f"(?:(?:{'|'.join(map(re.escape, plain))})"
        f"|(?=[a-z0-9_-]{{0,32}}+%)(?:{spelled}))(?:{_INDEX})*+="
    )


_URL_ACCESS_TOKEN = (
    _URL_PARAM_START + _AFTER_SEMICOLON + "(?i:" + _parameter_names(["access_token"]) + ")"
    r"([^&#\s\"'\\<>\[\]{}$*][^&#\s\"'\\<>]{7,})"
)
# The other credential parameters, named in :mod:`_url_params`. An exception message
# quotes a request path alone (``url: /v1?api-key=…``), so no scheme is required.
# ``access_token`` keeps the rule above.
#
# A nested name (``user[password]=``) counts by its innermost part, as in
# :func:`_url_params.innermost_name`; an index (``token[]=``) is no part. With
# percent-encoded brackets it can only be a query or a form body, so no separator is
# required and the first parameter of a body is read too; ``x[token]=`` without one is
# also an assignment in code. The runs are possessive and hold no character a parameter
# starts after, so the scan stays linear.
_NESTED_NAMES = "(?:" + "|".join(re.escape(n) for n in NESTED_CREDENTIAL_PARAMS) + ")"
_NAME_RUN = r"(?:[^?&#;=\s\"'\\<>\[\]%]|%(?!5[bd]))*+"
_INNERMOST = rf"(?:\[|%5b){_NESTED_NAMES}(?:\]|%5d)(?:{_INDEX})*+="
_URL_CREDENTIAL = (
    rf"(?:(?i:%5b{_NESTED_NAMES}%5d(?:{_INDEX})*+=)"
    rf"|{_URL_PARAM_START}{_AFTER_SEMICOLON}(?i:"
    + _parameter_names(
        n for n in RECORDED_CREDENTIAL_PARAMS if n not in ("access_token", "code")
    )
    + "|" + _parameter_names(["code"]) + rf"(?=[^&#\s\"'\\<>]{{{CODE_MIN_CHARS}}})"
    rf"|{_NESTED_NAMES}(?:{_INDEX})++="
    rf"|{_NAME_RUN}(?:(?!{_INNERMOST})(?:\[|%5b){_NAME_RUN}(?:\]|%5d))*+{_INNERMOST}))"
    r"([^&#\s\"'\\<>\[\]{}$*][^&#\s\"'\\<>]{7,})"
)

# A credential parameter and a password in a URL that is itself a value, so its punctuation is
# percent-encoded: `?next=%2Fcb%26token%3Dx`. How often it is encoded (group 1: nothing,
# `25` or `2525`) decides where a value ends: at a character that ends a plain one, encoded
# as often as the URL, or once, for the text around it. What is encoded more often belongs
# to the value. A whole text can be encoded too, and its spaces and quotes must end a value
# as they do in the plain text, or prose about `?token=` is masked.
# `quote(url, safe="[]")` and the like leave some of the punctuation as it is.
_ENCODED_INDEX = r"(?:%(?:25){0,2}5[bB][0-9]*+%(?:25){0,2}5[dD]|\[[0-9]*+\])*+"
_ENCODED_EQUALS = r"(?:=|%(?:25){0,2}3[dD])"
_ENCODED_SPACE = "0[9a-dA-D]|20"
# A character of a value, encoded or not. One outside ASCII is several escapes.
_ENCODED_CHAR = (
    rf"(?>(?!%(?:LEVEL)?(?:{_ENCODED_SPACE}|2[2367]|3[cCeE]|5[cC]))"
    r"(?:%(?:LEVEL)?[0-9a-fA-F]{2}(?:%(?:LEVEL)?[89abAB][0-9a-fA-F])*+|[^&#\s\"'\\<>]))"
)
_ENCODED_NAMES = "|".join(re.escape(n) for n in RECORDED_CREDENTIAL_PARAMS if n != "code")
_ENCODED_NESTED = (
    r"[A-Za-z0-9_.\-]{1,64}+(?:OPEN(?!(?i:NAMES)CLOSE)[A-Za-z0-9_.\-]{0,64}+CLOSE){0,8}+"
    r"OPEN(?i:NAMES)CLOSE"
).replace("OPEN", r"(?:%LEVEL(?:5[bB])|\[)").replace("CLOSE", r"(?:%LEVEL(?:5[dD])|\])").replace(
    "NAMES", _NESTED_NAMES
)
_ENCODED_URL_CREDENTIAL = (
    r"(?=[%?&#=\\])(?:%((?:25){0,2})(?:3[fF]|26|23)"
    rf"(?:(?i:{_ENCODED_NAMES}|code(?={_ENCODED_INDEX}{_ENCODED_EQUALS}"
    + _ENCODED_CHAR.replace("LEVEL", r"\1") + rf"{{{CODE_MIN_CHARS}}}))"
    "|" + _ENCODED_NESTED.replace("LEVEL", r"\1") + rf"){_ENCODED_INDEX}{_ENCODED_EQUALS}"
    # The first parameter of an encoded body (`=user%5Bpassword%5D%3Dx`), or a name of
    # which only the `=` is encoded (`?token%3Dx`). Group 3 is how often.
    r"|(?:[?&#]|\\u0026|(=))(?:amp;)?(?=[A-Za-z0-9_.\-]{1,64}+(?:\[[A-Za-z0-9_.\-]{0,64}+\]){0,9}+"
    r"%((?:25){0,2})(?:3[dD]|5[bB]))"
    "(?:" + _ENCODED_NESTED.replace("LEVEL", r"\3") + rf"|(?(2)(?!)|(?i:{_ENCODED_NAMES})))"
    rf"{_ENCODED_INDEX}%\3(?:3[dD]))"
    # Not a placeholder: `{`, `}`, `[`, `]`, `$`, `*`, `<` or `>`.
    r"(?![\[\]{}$*]|%(?:(?(1)\1|\3))?(?:7[bBdD]|5[bBdD]|24|2[aA]|3[cCeE]))"
    "(" + _ENCODED_CHAR.replace("LEVEL", r"(?(1)\1|\3)") + "{8,}+)"
)
# The password, up to the last `@` before the path, as `url-password` reads a plain web URL.
# The scheme, the colon or the `@` can be left as it is (`quote(url, safe=":/")`); with all of
# them plain it is a plain URL, for `url-password`. Group 1 is unset after a plain scheme.
_ENCODED_URL_PASSWORD = (
    # A scheme before it, not another escape (`%7D%3A%2F%2F`).
    r"(?:%(?=(?:25){0,2}3[aA])(?<=[A-Za-z0-9+.\-]%)(?<!%[0-9a-fA-F]{2}%)(?<!%25[0-9a-fA-F]{2}%)"
    r"(?<!%2525[0-9a-fA-F]{2}%)((?:25){0,2})3[aA](?:%\1(?:2[fF])|/){2}"
    rf"(?:(?!%\1(?:{_ENCODED_SPACE}|2[23fF]|3[acefACEF]|40|5[bcBC]))[^\s\"<>\\&#/?:@\[]"
    r"|\[REDACTED:[a-z0-9\-]{1,64}+(?::sha256:[0-9a-f]{8})?\])*+(?:%\1(?:3[aA])|:)"
    r"|://(?<=[A-Za-z0-9+.\-]://)(?:[^\s\"<>\\&#/?:@\[]"
    r"|\[REDACTED:[a-z0-9\-]{1,64}+(?::sha256:[0-9a-f]{8})?\])*+:"
    # With a plain `@` further on, `%40` is a character of a plain URL's password.
    r"(?![^\s\"<>\\/?#@]*+@))"
    r"(?!(?:\[REDACTED|%(?(1)\1)(?:5[bB])REDACTED|(?:\*|%(?(1)\1)(?:2[aA]))+(?:%(?(1)\1)(?:40)|@)))"
    rf"((?:(?!%(?(1)\1)(?:{_ENCODED_SPACE}|2[23fF]|3[cefCEF]|5[cC]))[^\s\"<>\\&#/?])+)"
    # `docker://name:tag@sha256:<hex>` is a reference.
    r"(?=(?:%(?(1)\1|(?:25){0,2})(?:40)|(?(1)@|(?!)))(?!sha\d{3}[%:]))"
)


# The `url-password` rule reads most URLs further than web ones: the password in a
# database, cache or broker URL may hold `/`, `?` or `#` unescaped (base64 does). In a web
# URL these end the authority, and an `@` further on is common in a path (`/@scope/pkg`),
# so there it takes more to read one as a password (:data:`_LONG_WEB_PASSWORD`). In an ssh
# one a path may follow the colon (`git+ssh://git@host:org/repo@v1`): never read further.


def _at_scheme(*schemes: str) -> str:
    """True right after the `://` of one; a look-behind has a fixed width, hence one each."""
    return "(?:" + "|".join(rf"(?<=(?i:{scheme})://)" for scheme in schemes) + ")"


_AT_WEB_SCHEME = _at_scheme("http", "https", "ws", "wss")
_AT_SSH_SCHEME = _at_scheme("ssh")
_ESCAPED_CHAR = r"\\u[0-9a-fA-F]{4}"
# A "?" that opens a query string (`?name=`) is not part of a password, so an "@" in a
# query value is left alone.
_NOT_A_QUERY = r"\?(?![A-Za-z_][A-Za-z0-9_.\-]{0,63}+=)"
# `host:port/…`: its "@" further on belongs to the path, unless what follows says otherwise.
_PORT = r"(?:0|[1-9]\d{0,3}|[1-5]\d{4}|6[0-4]\d{3}|65[0-4]\d{2}|655[0-2]\d|6553[0-5])(?=[/?#,])"
# After the "@", the hosts of a login: with a port, a path or a query. `@v2/` is a version.
_HOST = r"(?:[A-Za-z0-9][A-Za-z0-9._\-]{0,252}+|\[[0-9A-Fa-f:.]{2,45}+\])"
_PORT_NUMBER = r"\d{1,5}+(?![0-9A-Za-z])"
# In these schemes `name:tag/path@ref` is a reference, right after the `://`: a version or a
# digest stands where the host would, or the tag and path hold only letters and no port
# follows. `s3n://<id>:<secret>@bucket` is a login, and its secret has more than letters.
_REFERENCE = (
    _at_scheme("s3", "s3a", "s3n", "gs", "docker", "oci", "grpc", "grpcs")
    + r"[^\s:/?#\"<>\\\[@]++:"
    r"(?:(?:[^\s:\"'<>\\@]++|:(?!//))*+"
    r"@(?:v\d++(?:\.\d++)*+(?:-?(?:alpha|beta|rc)[\w.]*+)?|sha\d{3}:[0-9a-f]{32,}+)(?![\w.:/@\-])"
    rf"|[A-Za-z._\-]*+/[A-Za-z._/\-]*+@(?!{_HOST}:{_PORT_NUMBER}))"
)
_LOGIN_HOST = (
    r"(?!v\d++(?:\.\d++)*+/|sha\d{3}:)"
    rf"{_HOST}(?:,{_HOST}){{0,8}}+(?::{_PORT_NUMBER}|/|\?[A-Za-z_])"
)
_TO_AT = rf"(?:[^\s\"'<>\\@?:]++|:(?!//)|'(?![,.;+)\]}}])|{_NOT_A_QUERY}|{_ESCAPED_CHAR})"
# What a path name rarely has: a digit before a letter, or a sign.
_NO_PATH_NAME = r"(?=(?:[^\s@\"'<>\\:]|:(?!//)){0,256}?(?:\d[A-Za-z]|[+=!%*~]))"
# Up to the first "@", across `/ ? #`, stopping at a quote that closes a string in code;
# any further "@" of the authority; and, for a password holding both "@" and "/", a later
# "@" reached without passing a list separator or a quote. No part here or above runs past
# a "://", so the scan of a long string of URLs stays linear.
_LONG_PASSWORD_TEXT = (
    rf"{_TO_AT}++"
    rf"(?:@(?:[^\s/?#\"<>\\@]++|{_ESCAPED_CHAR})*+)*"
    rf"(?:(?:[/#]|{_NOT_A_QUERY})"
    rf"(?:[^\s\"'`<>\\@?:,;|()]++|:(?!//)|{_NOT_A_QUERY}|{_ESCAPED_CHAR})*+"
    rf"(?:@(?:[^\s\"'`<>\\@?:,;|()]++|:(?!//)|{_NOT_A_QUERY}|{_ESCAPED_CHAR})*+)*)?"
    r"(?=@)"
)
# What stands for a port in an example or a template. A name counts when it ends in `port`,
# with or without a number: `PORT1`, `http_port`, `ports.port2`.
_PORT_NAME = r"(?i:[a-z0-9_.\-]{0,32}port_?\d{0,3})"
# Outside a web URL a password may well hold a `/`, so only a template that names a port.
_PORT_TEMPLATE = (
    rf"(?:\$?\{{\{{?{_PORT_NAME}(?:[:!][^\s{{}}@/]{{0,32}}+)?\}}{{1,2}}+"
    rf"|\$\({_PORT_NAME}\)|%\({_PORT_NAME}\)[sd]|\${_PORT_NAME})[/?#,]"
)
_LONG_PASSWORD = (
    rf"(?:(?<=://:)|(?!{_PORT_TEMPLATE})(?:(?!{_PORT})"
    rf"|(?={_TO_AT}*+(?:@(?!{_LOGIN_HOST}){_TO_AT}*+)*+@{_LOGIN_HOST})"
    rf"|(?={_PORT}.{_NO_PATH_NAME})))" + _LONG_PASSWORD_TEXT
)
# In a web URL: only a password that holds `/`, `?` or `#`, and does not start with a port
# number or what stands for one in an example. A bare name after the "@" is no host here
# unless the text before it is no path name either.
_PORT_PLACEHOLDER = (
    r"(?:(?i:[a-z_]{0,32}port_?\d{0,3}|https?|x{1,5}|n{1,5}|p)"
    r"|\$?\{[^\s{}@/]{0,64}+\}|\$?\{\{[^\s{}@/]{0,64}+\}\}|\$\([^\s()@/]{0,64}+\)"
    rf"|\$(?:[A-Z_][A-Z0-9_]{{0,63}}+|{_PORT_NAME})|%(?:\([^\s()@/]{{0,64}}+\))?[sd])[/?#]"
)
_DOTTED_HOST = r"(?!v\d)[A-Za-z0-9\-]{1,63}+(?:\.[A-Za-z0-9\-]{1,63}+){1,8}+"
_LONG_WEB_PASSWORD = (
    rf"(?=[^\s\"'<>\\@/?#]*+[/?#])(?!{_PORT})(?!{_PORT_PLACEHOLDER})"
    rf"(?={_TO_AT}*+(?:@(?!{_LOGIN_HOST}|{_DOTTED_HOST}){_TO_AT}*+)*+"
    rf"@(?:{_LOGIN_HOST}|{_DOTTED_HOST})|{_NO_PATH_NAME})" + _LONG_PASSWORD_TEXT
)

# Key patterns — ordered from most to least specific to avoid false positives.
# A rule may set ``secret_group``: only that capture group is the secret -- it is
# what ``match_hash`` hashes and what is replaced; the rest of the match is the
# context that anchors it and stays in the capsule. Absent means the whole match.
# `named-secret-value`: only the name says that the value is a secret, so what is masked
# is kept narrow. The value has 8 characters or more, a digit and a letter; the exclusions
# are what a count over source code, logs and API answers found to be no secret.
#
# A quoted name (`"password": "x"`) is no match: in a stored JSON line it is a key, whose
# value a structure redacted string by string would keep, and digests are taken over both.
_NAMED_CHAR = r"[A-Za-z0-9_+/=~!@#%^*?.:\-]"
#: The four digits of a `\\uXXXX` escape, with the second escape of a surrogate pair: the two
#: are one character past U+FFFF. There must be one way only to read them. With two, a
#: look-ahead that fails tries every mix, in time exponential in the number of pairs.
_ESCAPED_CODE = (
    r"(?:[dD][89abAB][0-9a-fA-F]{2}(?:\\++u[dD][c-fC-F][0-9a-fA-F]{2})?+"
    r"|(?![dD][89abAB])[0-9a-fA-F]{4})"
)
#: The white space past ASCII, as `\s` reads it: it ends a value however it is written.
_SPACE_PAST_ASCII = r"0085|00[aA]0|1680|200[0-9aA]|202[89fF]|205[fF]|3000"
# A character of a value that is past ASCII: as it stands, or as JSON writes it (more
# backslashes for JSON inside JSON). Also the escape of a character that `_NAMED_CHAR` holds,
# as some writers put `+` or `=`.
# And `\/`, as PHP writes every slash.
_WIDE_CHAR = (
    r"(?:[^\x00-\x9f\s]|\\++/"
    # Not the 8-bit control codes (`\\u009b` starts a terminal sequence), nor ASCII.
    rf"|\\++u(?!00[0-9]|{_SPACE_PAST_ASCII}){_ESCAPED_CODE}"
    r"|\\++u00(?:2[135abdefABDEF]|3[0-9adfADF]|4[0-9a-fA-F]|5[0-9aefAEF]|6[1-9a-fA-F]"
    r"|7[0-9aeAE]))"
)
#: `next_token`, `PageToken` and the like mark a place in a list; a replay needs them.
_PAGING_WORDS = ("next", "page", "pagination", "continuation", "cursor", "update", "sequence")
_NOT_PAGING = "".join(rf"(?<!{word})(?<!{word}[ _-])" for word in _PAGING_WORDS)
_NAME_START = r"(?=[pPsStTaA])(?=(?i:pas|sec|tok|api|acc))"
_SECRET_NAME = (
    _NAME_START +
    # `existingSecret=name` in a Helm chart names a Kubernetes object.
    r"(?i:pass(?:word|wd|phrase)|(?<!existing)secret(?:[_-]?key)?|(?:api|access)[_ -]?key"
    rf"|(?=t){_NOT_PAGING}token)"
)
#: `password_<hex>-<secret>`: an underscore joins the words of one identifier, so it is a
#: separator only before a long hex run with more behind it. Without the rest, the run is
#: masked by its shape or left as an id. The run may already be another rule's marker.
_JOINED_VALUE = (
    r"(?:[0-9a-fA-F]{16,128}+|\[REDACTED:[a-z0-9\-]{1,64}+(?::sha256:[0-9a-f]{8})?\])"
    rf"[\-:](?={_NAMED_CHAR}{{0,64}}?[A-Za-z0-9]{{4}})"
)
#: Lower-case words joined by `_` or `.` and without quotes are code (`x = some_name.attr`).
_NOT_CODE = rf"(?![a-z0-9]{{0,64}}[_.][a-z0-9_.]{{0,128}}+(?!{_NAMED_CHAR}))"
_NO_SECRET = (
    r"(?![:=]|\*\*"
    r"|[A-Za-z0-9_.]{1,128}+[(\[{]"  # a call or a subscript
    r"|[A-Za-z][A-Za-z0-9+.\-]{0,30}+://"  # a URL: its own rules read it
    r"|[.~]{0,2}/[A-Za-z0-9_.\-]{1,64}+/"  # a path
    r"|(?i:(?:sha|md|blake)[0-9][0-9a-z]{0,5}[:\-]"  # a digest that names its algorithm
    r"|(?:env|file|vault|arn|ref|op):"  # where the secret is, not the secret
    r"|your[_-]|x{4}))"  # a placeholder
)
#: The spaces and tabs between a name, its separator and its value, on one line: a config that
#: aligns its columns writes many. A tab is `\t` in a stored JSON line.
_SPACING = r"(?:[ \t]|\\++t){0,64}+"
_SOME_SPACING = r"(?:[ \t]|\\++t){1,64}+"
_NAMED_HEAD = (
    # Not a part of a path or an ARN (`...:secret:aws/x`).
    rf"(?<![:/]){_SECRET_NAME}"
    # A quote in JSON text that is itself a JSON string has 1, 3, 7, ... backslashes. All are
    # read: a stored line has one level more than the string whose digest is taken.
    rf"(?:{_SPACING}[:=]{_SPACING}" r"\\*+[\"']"
    rf"|=|:{_SPACING}"
    rf"|{_SOME_SPACING}={_SPACING}{_NOT_CODE}"
    rf"|_(?={_JOINED_VALUE}))"
    + _NO_SECRET
)
_VALUE_START = (
    # Looked for before the value is read: once it is, the match cannot fail, so no text is
    # read twice and the scan stays linear.
    rf"(?={_NAMED_CHAR}{{8}})(?={_NAMED_CHAR}{{0,64}}?[0-9])"
    rf"(?={_NAMED_CHAR}{{0,64}}?[A-Za-z])"
)
#: The name and, right after it, the start of a value.
_NAMED_VALUE = _NAMED_HEAD + _VALUE_START
# The same over characters past ASCII, for the value that is masked. The look-arounds that
# *reject* a match keep the plain form, so that nothing they let through is now refused.
_UNIT = rf"(?:{_NAMED_CHAR}|{_WIDE_CHAR})"
#: A path or a URL written with `\/`, which `_NO_SECRET` leaves when it is written with `/`.
_ESCAPED_PLACE = (
    r"(?:[.~]{0,2}\\++/[A-Za-z0-9_.\-]{1,64}+\\++/"
    r"|[A-Za-z][A-Za-z0-9+.\-]{0,30}+:(?:\\++/){2})"
)
# The plain start comes first: a value it takes was masked before, and stays so.
_WIDE_VALUE_START = (
    rf"(?:{_VALUE_START}|(?!{_ESCAPED_PLACE})"
    rf"(?={_UNIT}{{8}})(?={_UNIT}{{0,64}}?[0-9])(?={_UNIT}{{0,64}}?[A-Za-z]))"
)
_NAMED_SECRET = _NAMED_VALUE + rf"({_NAMED_CHAR}++)"

# The same after an arrow, `:=` or `==`. No JSON key has one of these behind it, so the name
# may be quoted, or stand in brackets. A tab is escaped in a stored line, `>` in some JSON.
_GAP = _SPACING
_GT = r"(?:>|\\++u003[eE]|&gt;)"
_ARROW = rf"={{1,2}}{_GT}|:=|={{2,3}}+(?!{_GT})"
_ARROW_NAMED_HEAD = (
    # `:password => "x"` is a Ruby symbol.
    rf"(?<!/){_SECRET_NAME}(?:\\*+[\"'])?(?:"
    # PHP: `["password"]=>` and, often on the next line, `string(15) "x"`; `[password] => x`.
    rf"\]?{_GAP}={_GT}(?:[ \t\r\n]|\\++[rnt]){{0,64}}+string(?:\([0-9]{{1,6}}\))? \\*+[\"']"
    rf"|\]{_GAP}={_GT}{_GAP}"
    rf"|\]?{_GAP}(?:{_ARROW}|-{_GT}){_GAP}\\*+[\"']"
    # Without quotes, `token->x` is a member in C and PHP, and `tiktoken==0.12.0rc1` a version.
    rf"|\]?{_GAP}(?:{_ARROW}|-{_GT}(?=[ \t]|\\++t)|(?:(?<=[ \t])|(?<=\\t))-{_GT}){_GAP}"
    rf"(?!v?[0-9]{{1,8}}\.[0-9]){_NOT_CODE})"
    + _NO_SECRET
)
_ARROW_NAMED_VALUE = (
    _ARROW_NAMED_HEAD + _WIDE_VALUE_START +
    # It must not take the next name with it (`password => a1token = "x"`): the value after that
    # one would have no name left. The same once that value is masked, so that a second pass
    # changes nothing. Looked for in the first 128 characters, for linear time.
    rf"(?!{_NAMED_CHAR}{{0,128}}?"
    rf"(?={_SECRET_NAME}(?:(?<=(?i: key))|(?![:=]{{1,3}}+{_NAMED_CHAR})))"
    rf"(?:{_NAMED_HEAD}|{_ARROW_NAMED_HEAD})(?:\[REDACTED:|{_VALUE_START}))"
)

#: The name of another secret and its separator: where the rest of a value, and a further
#: part of a token, stops, so that the value after that name keeps a name.
_NEXT_NAME = _SECRET_NAME + r"""(?:\\*+["'])?""" + _SPACING + r"[:=]"
#: A secret's name with what may follow it in any of the forms above. A value that goes on
#: past ASCII stops before one, so that the value after that name keeps its name.
# Not one right after a `/`: no rule reads a name there, so the value goes on over it.
_ANOTHER_NAME = (
    r"(?<!/)" + _SECRET_NAME
    + r"""(?=(?:\\*+["'])?\]?(?:[ \t]|\\++t)*+(?:[:=_]|-(?:>|&gt;|\\++u003[eE])))"""
)
#: A value from its first character: plain ones, then on over any character past ASCII.
_VALUE_TEXT = (
    rf"{_NAMED_CHAR}*+(?:{_WIDE_CHAR}(?:(?!{_ANOTHER_NAME}){_NAMED_CHAR})*+)*+"
)
#: What is left of a value when another rule took only its start. Four letters or digits in
#: a row, so that punctuation and an ending such as ``-v2`` stay. So does what starts with ``@``:
#: after a token that is the host of a URL (``x-access-token:<token>@host/repo``).
_VALUE_REST = (
    rf"(?!@)(?={_UNIT}{{0,64}}?[A-Za-z0-9]{{4}})"
    rf"((?!{_NEXT_NAME})(?={_UNIT})(?:(?!{_NEXT_NAME}){_NAMED_CHAR})*+"
    rf"(?:{_WIDE_CHAR}(?:(?!{_ANOTHER_NAME}){_NAMED_CHAR})*+)*+)"
)
_VALUE_REST_RE = re.compile(_VALUE_REST)
#: The same in a text where the start has already been replaced by its marker. One marker
#: then stands for the whole value, as :func:`_mask_marked_values` writes it in a structure:
#: a digest over the structure has to agree with the stored line.
_MARKED_REST_RE = re.compile(
    rf"{_NAME_START}(?:{_NAMED_HEAD}|{_ARROW_NAMED_HEAD})"
    r"((?:\[REDACTED:[a-z0-9\-]{1,64}+(?::sha256:[0-9a-f]{8})?\])++" + _VALUE_REST + ")"
)

# `password-field`: the value under a quoted key, as JSON and a Python dictionary write it. A
# structure redacted string by string reads the same key (:func:`_mask_password_field`), so a
# digest over the structure agrees with the stored line. Only words for a password: under
# `token` or `secret` a document often holds something else.
_PASSWORD_WORD = r"(?i:pass(?:word|wd|phrase))"
_PASSWORD_KEY_RE = re.compile(_PASSWORD_WORD + r"\Z")
_MARKERS = r"(?:\[REDACTED:[a-z0-9\-]{1,64}+(?::sha256:[0-9a-f]{8})?\])++"
# No quote, backslash or space, so the value ends where its string does and none is cut. The
# same length and mix as a value after a name, or the rest of one that another rule started.
# An escape of any other character is that character, as it is in the structure.
_FIELD_CHAR = (
    r"(?:[^\"'\\\s]|\\++/"
    rf"|\\++u(?!00[01]|00(?:2[027]|5[cC])|{_SPACE_PAST_ASCII}){_ESCAPED_CODE})"
)
_FIELD_VALUE = (
    rf"(?!{_MARKERS}(?:\\*+[\"']|\Z))"  # masked already
    + _NO_SECRET
    + rf"(?!{_ESCAPED_PLACE})"
    # A percent-encoded URL, or a query that holds one: its own rules read it.
    + rf"(?!{_FIELD_CHAR}{{0,64}}?%(?:25)*+3[Aa]%(?:25)*+2[Ff])"
    + rf"(?:(?={_MARKERS})|(?={_FIELD_CHAR}{{0,64}}?[0-9])(?={_FIELD_CHAR}{{0,64}}?[A-Za-z]))"
    + rf"{_FIELD_CHAR}{{8,}}+"
)
_PASSWORD_VALUE_RE = re.compile(_FIELD_VALUE)
# The closing quote is written as the opening one is, and the object or list goes on.
_PASSWORD_FIELD = (
    r"(?=[pP])" + _PASSWORD_WORD
    + r"""\\*+["']""" + _SPACING + ":" + _SPACING + r"""(\\*+)(["'])"""
    + rf"({_FIELD_VALUE})"
    + r"(?=\1\2(?:\s|\\++[rnt]){0,64}+[,}\]])"
)

# `credential-field`: the same for a key that says which token or secret it holds. A bare
# `token` or `secret` is not one, for the reason above; nor is `tokenId` or `maxTokens`, which
# do not end in the word.
_CREDENTIAL_WORD = (
    r"(?:(?i:access|refresh|auth|session|bearer|api)[_\-]?(?i:token)"
    r"|(?i:client|app|consumer)[_\-]?(?i:secret)"
    # ``id_token`` and ``userIdToken``, not ``paidToken``.
    r"|(?:(?<![A-Za-z])(?i:id)|(?<=[a-z])Id)[_\-]?(?i:token))"
)
_CREDENTIAL_KEY_RE = re.compile(_CREDENTIAL_WORD + r"\Z")
#: ``${NAME}`` says where the secret is, not what it is.
_BRACED_NAME = r"\$\{[A-Za-z_][A-Za-z0-9_]{0,64}+\}"
_BRACED_NAME_RE = re.compile(_BRACED_NAME)
_CREDENTIAL_FIELD = (
    r"(?=[aArRsSbBcCiI])" + _CREDENTIAL_WORD
    + r"""\\*+["']""" + _SPACING + ":" + _SPACING + r"""(\\*+)(["'])"""
    + rf"(?!{_BRACED_NAME}\\*+[\"'])({_FIELD_VALUE})"
    + r"(?=\1\2(?:\s|\\++[rnt]){0,64}+[,}\]])"
)

# `api-key-field`: the same for a key that says it holds an API key: `api_key`, `apiKey`,
# `x-api-key`. Not `api_key_id` or `apiKeyEnv`, which do not end in the word.
_API_KEY_WORD = r"(?i:api[_\-]?key)"
_API_KEY_KEY_RE = re.compile(_API_KEY_WORD + r"\Z")
#: A config often says here where the key is: a variable, a template, a placeholder in angle
#: brackets or the name of an environment variable.
_KEY_REFERENCE = (
    r"(?:\$\{|\$\(|\$[A-Z_]|\{\{|<|%[A-Z_][A-Z0-9_]*+%|os\.environ/"
    rf"|[A-Z]++(?:_[A-Z0-9]++)++(?!{_FIELD_CHAR}))"
)
_API_KEY_VALUE = rf"(?!{_KEY_REFERENCE}){_FIELD_VALUE}"
_API_KEY_VALUE_RE = re.compile(_API_KEY_VALUE)
# A line that holds only the pair, as a fragment of a config prints it, is read too.
_API_KEY_FIELD = (
    r"(?=[aA])" + _API_KEY_WORD
    + r"""\\*+["']""" + _SPACING + ":" + _SPACING + r"""(\\*+)(["'])"""
    + rf"({_API_KEY_VALUE})"
    + r"(?=\1\2(?:(?:\s|\\++[rnt]){0,64}+(?:[,}\]]|\Z)"
    + r"""|[ \t]{0,4}+(?:\r?\n|\\++[rn]|\\*+["'])))"""
)

# An opaque bearer token has no shape of its own. After an `Authorization` name any run
# of 8 is one; anywhere else it needs 16 characters and a digit, which prose such as
# "bearer authentication" has not. A word that names a value (`Bearer x2_password="…"`) is
# left to the named rule: masked as the token, it would leave the value with no name.
_TOKEN68 = r"[A-Za-z0-9._~+/\-]"
_BEARER = (
    r"(?=(?i:authorization|bearer))(?:(?i:authorization)\\{0,8}[\"']?\s{0,8}[:=,]?\s{0,8}(?:\\{0,8}[\"'])?"
    r"(?i:bearer)[ \t]{1,8}(?=" + _TOKEN68 + r"{8})"
    r"|(?:" + _not_inside("[A-Za-z0-9_]") + f"|{_AFTER_ANY_ESCAPE})" + r"(?i:bearer)[ \t]{1,8}"
    r"(?=" + _TOKEN68 + r"{16})(?=[A-Za-z._~+/\-]{0,256}+[0-9]))"
    # Words of a name, not an opaque token that runs into one: letters, then a few digits.
    r"(?!(?:[A-Za-z]{0,20}+[0-9]{0,4}+[_.\-]){0,6}[A-Za-z]{0,20}?[0-9]{0,4}" + _NAMED_VALUE + ")"
    # Also the parts after a `:`, as in `<key id>:<secret>`.
    r"(" + _TOKEN68 + r"{8,}+={0,2}"
    r"(?::(?![A-Za-z0-9_.\-]{0,64}?" + _NEXT_NAME + r")" + _TOKEN68 + r"{4,}+={0,2})*+)"
)

# `split-bearer-token`: a token that `bearer-token` reads only up to an apostrophe inside it,
# or not at all when the part before it is short. What follows has 8 characters or more and a
# digit, which the word after ``token's`` has not. The first part may be masked already; it
# holds no `=`, so that ``Bearer x_password='…'`` stays a name and its value.
_SPLIT_BEARER = (
    r"(?=(?i:authorization|bearer))(?:(?i:authorization)\\{0,8}[\"']?\s{0,8}[:=,]?\s{0,8}"
    r"(?:\\{0,8}[\"'])?(?i:bearer)[ \t]{1,8}"
    r"|(?:" + _not_inside("[A-Za-z0-9_]") + f"|{_AFTER_ANY_ESCAPE})" + r"(?i:bearer)[ \t]{1,8})"
    r"((?:\[REDACTED:bearer-token(?::sha256:[0-9a-f]{8})?\]|" + _TOKEN68 + r"{1,64}+)"
    r"'{1,4}+(?=[A-Za-z0-9])(?=" + _TOKEN68 + r"{0,64}?[0-9])" + _TOKEN68 + r"{8,}+={0,2}+)"
)

# `split-api-key`: an `sk-` key with an apostrophe inside it, as a shell or YAML writes one,
# which leaves too little on one side for the key rules. What follows has 8 characters or
# more and a digit, as for a split `Bearer` token, and is no name with a value of its own.
# `'sk-'name=…` names a prefix. The first part is read whole, so a long key split in its
# middle keeps nothing; no start lies inside it, which keeps the scan linear.
# `Basic <base64 of user:password>` after an `Authorization` name, or as the whole of a
# string, as a header's value in a structure is. Prose such as "Basic authentication" has
# no digit, `+`, `/`, `=` or second capital.
_BASIC_AUTH = (
    r"(?=(?i:authorization|basic))"
    r"(?:(?i:authorization)\\{0,8}[\"']?\]?\s{0,8}[:=,]?\s{0,8}"
    r"(?:b?\\{0,8}[\"'])?(?i:basic)[ \t]{1,8}"
    r"|\A(?i:basic)[ \t]{1,8}(?=[A-Za-z0-9+/]{8,}+={0,2}\Z))"
    r"(?=[A-Za-z0-9+/][A-Za-z0-9+/]*[0-9+/=A-Z])([A-Za-z0-9+/]{8,}+={0,2})"
)
# The cookies of a `Cookie` or `Set-Cookie` header, when one of them holds 8 characters or
# more. The whole list goes: which of them is the session is not known. A value that starts
# like a template (`${SID}`, `{sid}`, `<sid>`) or a masked value does not count, nor does
# that of a `Domain`, `Path`, `Expires` or `Max-Age` attribute.
_COOKIE_NAME = r"[A-Za-z0-9_.\-%~!+^]{1,128}"
_COOKIE_VALUE = r"""[^;\s"'\\\[\]<{$]"""
#: A value may stand in double quotes (RFC 6265), as they are or escaped.
_COOKIE_QUOTE = r'''(?:\\{0,8}")'''
_COOKIE_PAIR = rf"{_COOKIE_NAME}={_COOKIE_QUOTE}?{_COOKIE_VALUE}"
#: A value that opens a bracket and closes it before the next `;`: a template or unquoted
#: JSON, which holds quotes and spaces. Read whole, so the cookies after it are reached.
#: A bare quote counts only around a JSON key or value, or the match would run past the end
#: of the string that holds the header in a serialized record.
_COOKIE_BRACKET = (
    r"""[{\[<](?:[^;\r\n"\\]{1,64}+|\\[^;\r\n]|"[^;\r\n"\\]{0,256}+"(?=\s{0,8}[:,}\]]))"""
    r"""{0,64}+(?<=[}\]>])(?=;)"""
)
_COOKIE_ITEM = (
    rf"""{_COOKIE_NAME}=(?:{_COOKIE_BRACKET}"""
    rf"""|{_COOKIE_QUOTE}[^;,\s"'\\]++{_COOKIE_QUOTE}|[^;\s"'\\]*+)"""
)
#: The value that makes the list a secret.
_COOKIE_TELLING = rf"(?!(?i:domain|path|expires|max-age)=){_COOKIE_PAIR}{{8}}"
#: A part passed over on the way to it: a cookie or an attribute, or a name alone (`Secure`).
_COOKIE_PASSED = (
    rf"""{_COOKIE_NAME}(?:=(?:{_COOKIE_BRACKET}"""
    rf"""|{_COOKIE_QUOTE}?[^;\s"'\\]{{0,1024}}+{_COOKIE_QUOTE}?))?;[ \t]?"""
)
_COOKIE = (
    # The word ends there: `cookie_secret=…` and `cookies=…` are names of their own.
    r"(?=(?i:set-cookie|cookie))(?i:(?:set-)?cookie)(?![A-Za-z0-9_.\-])"
    # `Cookie: …`, `headers["Cookie"] = "…"`, and a name and value listed as a pair. With only
    # a space between, the word is `--cookie`, `HTTP_COOKIE`, `Cookie`, or the name a string is
    # read under: "the cookie name=sessionid" is a sentence.
    r"(?:\\{0,8}[\"']\]?\s{0,8},\s{0,8}b?\\{0,8}[\"']"
    r"|\\{0,8}[\"']?\]?\s{0,8}(?:[:=]\s{0,8}(?:b?\\{0,8}[\"'])?|b?\\{0,8}[\"'])"
    r"|(?:(?<=\Acookie)|(?<=[_\-]cookie)|(?<=Cookie)|(?<=COOKIE))[ \t]{1,8})"
    # The list starts with `name=`. The count is bounded: a text of many `cookie=` in one
    # list is read once from each of them.
    rf"(?={_COOKIE_NAME}=)(?=(?:(?!{_COOKIE_TELLING}){_COOKIE_PASSED}){{0,64}}+{_COOKIE_TELLING})"
    rf"({_COOKIE_ITEM}(?:;[ \t]?(?:{_COOKIE_ITEM}|{_COOKIE_NAME}))*+)"
)

# A password given to a command. Only the password is replaced. The word of the command must
# stand before it on the same line (or a continued one), within 512 characters, so that
# `-u` and `-p` of other tools are not read. A variable (`$PASS`, `{pw}`, `<pw>`) stays.
# Single character classes: an alternation tried at each character costs several times more.
_SAME_COMMAND = r"[^\n|]{0,512}?(?:\\\r?\n[^\n|]{0,512}?){0,4}?"
# `curl -b` takes the cookies themselves, or the name of a file that holds none of them.
_CURL_SWITCHES = r"[sSkvfLiINgqOJ46#]{0,8}?"
_CURL_COOKIE = (
    r"""curl(?:\.exe)?(?=[\s"'\\])""" + _SAME_COMMAND +
    rf"""-(?<=[\s"']-){_CURL_SWITCHES}b"""
    r"""[ \t]{0,4}(?:\\{0,8}["'],[ \t]{0,4})?(?:\\{0,8}["'])?"""
    rf"(?={_COOKIE_NAME}=)(?=(?:(?!{_COOKIE_TELLING}){_COOKIE_PASSED}){{0,64}}+{_COOKIE_TELLING})"
    rf"({_COOKIE_ITEM}(?:;[ \t]?(?:{_COOKIE_ITEM}|{_COOKIE_NAME}))*+)"
)
# Cookies held as data: `cookies={"name": "value"}`, and the list `[{"name": …, "value": …}]`
# of a browser's storage state or a HAR file. From the first value of 8 characters or more,
# every value of the same container is replaced inside its quotes, and what stands between
# two of them stays, so that the structure around them still reads. No part passes a bracket,
# which keeps the scan linear.
_JAR_QUOTE = r"""\\{0,8}["']"""
#: Space between two parts, also written as ``\n`` in a serialized text.
_JAR_GAP = r"(?:\s|\\{1,8}[nrt]){0,64}+"
_JAR_TEXT = r"""[^"'\\\r\n]{0,4096}+"""
_JAR_TELLING = r"""(?![$<{\[])[^"'\\\r\n]{8,4096}+"""
_JAR_NAME = rf"""{_JAR_QUOTE}[^"'\\\r\n]{{0,128}}+{_JAR_QUOTE}{_JAR_GAP}:{_JAR_GAP}"""
_JAR_VALUE_FIELD = rf"""{_JAR_QUOTE}value{_JAR_QUOTE}{_JAR_GAP}:{_JAR_GAP}{_JAR_QUOTE}"""
#: What stands between two values of a list, and between two of an object.
_JAR_IN_LIST = rf"""{_JAR_QUOTE}[^\[\]]{{0,512}}?{_JAR_VALUE_FIELD}"""
_JAR_IN_OBJECT = rf"""{_JAR_QUOTE}{_JAR_GAP},{_JAR_GAP}{_JAR_NAME}{_JAR_QUOTE}"""
_JAR_IN_LIST_RE, _JAR_IN_OBJECT_RE = re.compile(_JAR_IN_LIST), re.compile(_JAR_IN_OBJECT)
#: Attributes of a cookie, which are no value of one.
_JAR_ATTRIBUTE = (
    rf"""{_JAR_QUOTE}(?i:domain|path|expires|max[-_]?age|same[-_]?site|url){_JAR_QUOTE}"""
)
_COOKIE_JAR = (
    r"(?=(?i:cookie))(?i:cookies?)(?![A-Za-z0-9_.\-])"
    rf"""(?:{_JAR_QUOTE}\]?)?{_JAR_GAP}[:=]{_JAR_GAP}"""
    # The list: up to the first `"value": "` that holds enough.
    rf"""(?:(?P<jar>\[){_JAR_GAP}\{{[^\[\]]{{0,4096}}?{_JAR_VALUE_FIELD}(?={_JAR_TELLING})"""
    # The object: past the pairs whose value tells nothing.
    rf"""|\{{{_JAR_GAP}(?:(?!(?!{_JAR_ATTRIBUTE}){_JAR_NAME}{_JAR_QUOTE}{_JAR_TELLING})"""
    rf"""{_JAR_NAME}(?:{_JAR_QUOTE}{_JAR_TEXT}{_JAR_QUOTE}|[^,{{}}\[\]"'\\\r\n]{{1,64}}+)"""
    rf"""{_JAR_GAP},{_JAR_GAP}){{0,64}}+"""
    rf"""(?!{_JAR_ATTRIBUTE}){_JAR_NAME}{_JAR_QUOTE}(?={_JAR_TELLING}))"""
    rf"""({_JAR_TEXT}(?={_JAR_QUOTE})"""
    rf"""(?(jar)(?:{_JAR_IN_LIST}{_JAR_TEXT}(?={_JAR_QUOTE})){{0,512}}+"""
    rf"""|(?:{_JAR_IN_OBJECT}{_JAR_TEXT}(?={_JAR_QUOTE})){{0,512}}+))"""
)
#: A password in one word; and after an opening quote `q` everything up to that quote, so
#: that a password with spaces does not stay from its first one on.
_ONE_WORD = r"""[^\s"'\\]{3,}+"""
_QUOTED_OR_WORD = (
    rf"""(?(q)(?:(?:(?!(?P=q))[^\\\r\n]){{3,256}}+(?=\\{{0,8}}(?P=q))|{_ONE_WORD})|{_ONE_WORD})"""
)
# `curl -u user:password`, `-sSu`, `-U`, `--user`, `--proxy-user`, also as list items written
# as text (`"-u", "user:password"`). Digits alone are a `uid:gid`, as of `docker run -u`.
_CURL_PASSWORD = (
    r"""curl(?:\.exe)?(?=[\s"'\\])""" + _SAME_COMMAND +
    r"""-(?<=[\s"']-)(?:[A-Za-z]{0,8}?[uU]|-(?:proxy-)?user(?![A-Za-z\-])=?)"""
    r"""[ \t]{0,4}(?:\\{0,8}["'],[ \t]{0,4})?(?:\\{0,8}(?P<q>["']))?"""
    r"""[^\s:"'\\\-][^\s:"'\\]{0,127}+:"""
    r"""(?![$<{\[%*])(?!\d{1,10}+(?![^\s"'\\]))"""
    rf"""({_QUOTED_OR_WORD})"""
)
# `mysql -p<password>`: attached only, as `-p name` asks for the password and names a
# database. Digits alone are a port, as in `docker run -p3306:3306`. The whole words
# `-print`, `-printf`, `-print0`, `-path`, `-perm` and `-prune` are options of `find`,
# whose path may end in `mysql`.
_MYSQL_PASSWORD = (
    r"(?:mysql(?:dump|admin|import|check|show|slap)?|mariadb(?:-dump|-admin|-import|-check)?)"
    r"""(?=[\s"'\\])[^\n|;&]{0,512}?(?:\\\r?\n[^\n|;&]{0,512}?){0,4}?"""
    r"""-(?<=[\s"']-)p(?!(?:rint[f0]?|ath|erm|rune)(?![^\s"'\\;|&<>)\]},`]))"""
    r"""(?:\\{0,8}(?P<q>["']))?(?![$<{\[*])(?!\d{1,5}+(?::\d{1,5}+)?+(?![^\s"'\\]))"""
    rf"""({_QUOTED_OR_WORD})"""
)
# `sshpass -p password`, attached or not. Only options of `sshpass` may stand before it: a
# later `-p` is the port of `ssh`.
_SSHPASS_GAP = r"""(?:\\{0,8}["'],)?[ \t]{1,4}(?:\\{0,8}["'])?"""
_SSHPASS_PASSWORD = (
    r"""sshpass(?:\.exe)?(?=[\s"'\\])"""
    rf"""(?:{_SSHPASS_GAP}-(?:[ve]|[fdP](?:{_SSHPASS_GAP})?[^\s"'\\,]{{1,256}}+)){{0,4}}+"""
    rf"""{_SSHPASS_GAP}-p"""
    r"""(?:\\{0,8}["'],)?[ \t]{0,4}(?:\\{0,8}(?P<q>["']))?(?![$<{\[*])"""
    rf"""({_QUOTED_OR_WORD})"""
)
# A `.pgpass` entry, `host:port:database:user:password`: five fields, the second one a usual
# PostgreSQL or pooler port, which a `file:line:column:…` message seldom has. It starts at the
# colon before the port, so that only colons are tried and not every word of a capsule.
# A `*` port is read only after a host that is `*`, `localhost`, or a name or address with a dot:
# in `arn:aws:secretsmanager:*:*:secret:aws/x` the same shape names a resource, not a password.
_PGPASS_ANY_PORT = r"\*(?:(?<=\*:\*)|(?<=localhost:\*){})".format(
    "".join(rf"|(?<=\.[A-Za-z0-9\-]{{{n}}}:\*)" for n in range(1, 13))
)
_PGPASS = (
    rf""":(?<=[A-Za-z0-9._\-*]:)(?:{_PGPASS_ANY_PORT}|5432|5433|6432|6543)"""
    # No `[` in the database or user: a marker of this rule must not read as a user name.
    r""":[^:\s"'\\\[]{1,63}+:[^:\s"'\\\[]{1,63}+:(?![$<{\[*])([^\s:"'\\]{3,}+)(?!:)"""
)
# Secret names no rule above reads: `…_PASS` and `…_PWD` (never `PWD`, the directory),
# `…SIGNING_KEY`, and the `AccountKey` of a connection string. Upper case only, as an
# environment variable is written, so that code (`db_pass = read()`) is not read.
_ENV_SECRET_NAME = (
    r"(?:(?:[A-Z][A-Z0-9]{0,32}+_){1,4}(?:PASS|PWD)|(?:[A-Z][A-Z0-9]{0,32}+_){0,4}SIGNING_KEY"
    r"|AccountKey|SharedAccessKey)"
)
#: A value of one word that is read as a secret after such a name.
_ENV_WORD = (
    # Not a flag, a number, a path, a variable, a reference or a call.
    r"""(?!(?i:true|false|yes|no|none|null|undefined)(?![^\s"'\\,;]))"""
    # Nor what a build or test log says after a name ending `_PASS`: a status, or prose.
    r"""(?!(?i:passed|failed|success|succeeded|failure|skipped|enabled|disabled|running|pending"""
    r"""|completed?|optional|required|unknown)[.:!]?+(?![^\s"'\\,;]))"""
    r"""(?!(?<=: )[A-Za-z][a-z]++[ \t]++[a-z]++(?![^\s"'\\,;.:]))"""
    # Nor a word in lower case (`release-key`, `changeme`), which is a name of something.
    r"""(?![a-z_.\-]++(?![^\s"'\\,;]))"""
    r"""(?!\d+(?![^\s"'\\,;]))(?!(?:vault|env|file|secret|arn|sha256|ssm|op|https?):)"""
    r"""(?![/.~$<{\[%*])(?![^\s"'\\,;(\[{]{0,128}+[(\[{])"""
    r"""[^\s"'\\,;]{6,}+"""
)
_ENV_SECRET = (
    r"(?=[A-Z])" + _not_inside("[A-Za-z0-9_]") +
    # The second form is a name and its value in a structure, read together.
    rf"(?:{_ENV_SECRET_NAME}" r"""(?:\\{0,8}["'])?[ \t]{0,4}[=:][ \t]{0,4}(?:\\{0,8}(?P<q>["']))?"""
    rf"|\A{_ENV_SECRET_NAME} " r"""(?=[^\s]+\Z))"""
    # Quoted and with a space: everything up to that quote, unless it starts like a variable,
    # a template, a path or code (`"DB_PASS=" + x`).
    r"""((?(q)(?:(?![\s$<{\[%*/.~+])(?=(?:(?!(?P=q))[^\\\r\n \t]){0,256}+[ \t])"""
    r"""(?:(?!(?P=q))[^\\\r\n]){6,256}+(?=\\{0,8}(?P=q))|"""
    + _ENV_WORD + r""")|""" + _ENV_WORD + r"""))"""
)

# The `auth` of a Docker configuration (base64 of `user:password`) and its tokens.
_DOCKER_AUTH = (
    r"""(?:"(?:auth|identitytoken|registrytoken)\\{0,8}"[ \t]{0,4}:[ \t]{0,4}\\{0,8}\""""
    r"""|\A(?:auth|identitytoken|registrytoken) (?=[^\s]+\Z))"""
    # Base64 has a length in fours; a word such as a method name has no digit, `+`, `/` or `=`.
    r"(?=[A-Za-z+/]{0,512}+[0-9+/=])"
    r"""((?:[A-Za-z0-9+/]{4}){4,}+(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?+)(?![A-Za-z0-9+/=_.\-])"""
)
# `_auth=` and `_authToken=` of an npmrc file.
_NPMRC_AUTH = (
    r"_auth(?<![A-Za-z0-9_.]_auth)(?:Token)?"
    r"""(?:[ \t]{0,4}=[ \t]{0,4}(?:\\{0,8}["'])?"""
    # The name and the value of a structure, read together.
    r"""|(?:(?<=\A_auth)|(?<=\A_authToken)) (?=[^\s]+\Z))"""
    rf"{_NOT_CODE}(?=[A-Za-z._+/\-]{{0,128}}+[0-9=])"
    r"""([A-Za-z0-9._+/\-]{12,}+={0,2}+)(?![(\[])"""
)

_SPLIT_APOSTROPHE = r"""(?:\\{0,4}+'(?:\\{0,4}+"'\\{0,4}+")?)"""
_SPLIT_SK_KEY = (
    r"(?=sk-)(?:" + _not_inside(r"[A-Za-z0-9_\-]") + f"|{_AFTER_ANY_ESCAPE})"
    r"""sk-(?!(?<='sk-)'[A-Za-z0-9_\-]{0,64}+\\{0,4}+["']?[ \t]{0,4}[=:])"""
    r"[A-Za-z0-9_\-]*+" + _SPLIT_APOSTROPHE +
    rf"(?:[A-Za-z0-9_\-]{{0,7}}+{_SPLIT_APOSTROPHE}){{0,4}}"
    rf"(?![A-Za-z0-9_\-]{{0,64}}?{_NEXT_NAME})"
    r"(?=[A-Za-z_\-]{0,64}?[0-9])[A-Za-z0-9_\-]{8,}+"
    rf"(?:{_SPLIT_APOSTROPHE}(?![A-Za-z0-9_\-]{{0,64}}?{_NEXT_NAME})[A-Za-z0-9_\-]++)*+"
)

_RULES: list[dict[str, Any]] = [
    # ADR-0193: our own credential format (`nvfk_<key_id>_<secret>`) — detect a
    # leaked NovaFabric API key in a capsule before anyone else does.
    {"id": "novafabric-api-key", "severity": "critical",
     "pattern": re.compile(r"nvfk_[A-Za-z0-9\-_]{8}_[A-Za-z0-9\-_]{30,60}")},
    # ADR-0205: webhook signing secret (`nvwh_<hook_id>_<secret>`) — same
    # posture as nvfk_ for our second first-party credential format.
    {"id": "novafabric-webhook-secret", "severity": "critical",
     "pattern": re.compile(r"nvwh_[A-Za-z0-9\-_]{8}_[A-Za-z0-9\-_]{30,60}")},
    # Before the key rules: one of them would take the part before the apostrophe and
    # leave the rest in clear.
    {"id": "split-api-key", "severity": "critical",
     "pattern": re.compile(_SPLIT_SK_KEY)},
    # No upper length bound on key bodies: a bound stops the match mid-key and
    # leaves the remainder in clear next to the [REDACTED] marker (pack 0.6.0).
    {"id": "anthropic-api-key", "severity": "critical",
     "pattern": re.compile(r"sk-ant-[A-Za-z0-9\-_]{20,}")},
    {"id": "openai-api-key", "severity": "critical",
     "pattern": re.compile(
         r"sk-(?:proj|svcacct|admin)-[A-Za-z0-9\-_]{20,}"
         r"|sk-(?!ant-)[A-Za-z0-9]{20,}"
     )},
    {"id": "huggingface-token", "severity": "high",
     "pattern": re.compile(r"hf_[A-Za-z0-9]{34,50}")},
    {"id": "replicate-api-key", "severity": "high",
     "pattern": re.compile(r"r8_[A-Za-z0-9]{37}")},
    # Both vendors document the prefix only, so the floor of 40 is below the lengths
    # other scanners report (52 and 48) and there is no upper bound.
    {"id": "groq-api-key", "severity": "high",
     "pattern": re.compile(r"gsk_[A-Za-z0-9]{40,}")},
    {"id": "perplexity-api-key", "severity": "high",
     "pattern": re.compile(r"pplx-[A-Za-z0-9]{40,}")},
    # Project and organization keys. The vendor documents these prefixes and no length.
    {"id": "together-prefixed-key", "severity": "high",
     "pattern": re.compile(r"tg[po]_v1_[A-Za-z0-9_\-]{40,}")},
    {"id": "langfuse-key", "severity": "medium",
     "pattern": re.compile(r"[ps]k-lf-[A-Za-z0-9\-]{30,50}")},
    {"id": "langsmith-key", "severity": "medium",
     "pattern": re.compile(r"ls__[A-Za-z0-9]{40,60}")},
    {"id": "langsmith-api-key", "severity": "high",
     "pattern": re.compile(_LANGSMITH)},
    {"id": "weaviate-api-key", "severity": "medium",
     "pattern": re.compile(r"wcs_[A-Za-z0-9]{30,50}")},
    {"id": "qdrant-api-key", "severity": "medium",
     "pattern": re.compile(r"qdrant_[A-Za-z0-9]{30,50}")},
    # Pack 0.7.0 (gitleaks `aws-access-token`): an access key id identifies the
    # account and is half of the credential pair.
    {"id": "aws-access-key-id", "severity": "high",
     "token": ("[A-Za-z0-9]", 20), "body": re.compile(_AWS_KEY_ID),
     "pattern": _prefixed(
         "A[3KSBC]", "[A-Za-z0-9]", _AWS_KEY_ID + r"(?![A-Za-z0-9])"
     )},
    # The secret access key has no prefix: alone it is any 40-char base64 run, so a
    # bare-value rule would redact digests and ids (the ADR-0261 failure class). It
    # is matched only when its key name anchors it -- env/ini/YAML/JSON (including
    # JSON-escaped quotes inside a JSONL string), boto kwargs, STS `SecretAccessKey`
    # output and `--aws-secret-access-key <value>`. Only the value is redacted.
    {"id": "aws-secret-access-key", "severity": "critical",
     "secret_group": 1,
     "body": re.compile(_AWS_SECRET), "after": re.compile(_AWS_SECRET_END),
     "pattern": re.compile(_AWS_SECRET + _AWS_SECRET_END)},
    # Pack 0.7.0 (gitleaks `github-pat`, `github-oauth`, `github-app-token`,
    # `github-refresh-token`, `github-fine-grained-pat`). No upper length bound,
    # for the reason given above the Anthropic rule.
    {"id": "github-token", "severity": "critical",
     "body": re.compile(_GITHUB_TOKEN),
     "pattern": _prefixed("gh[pousr]_", "[A-Za-z0-9_]", _GITHUB_TOKEN)},
    {"id": "github-fine-grained-pat", "severity": "critical",
     "body": re.compile(_GITHUB_PAT),
     "pattern": _prefixed("github_pat_", "[A-Za-z0-9_]", _GITHUB_PAT)},
    # Pack 0.15.11. Before `jwt`, which does not start after the `_` of the app id.
    {"id": "github-app-installation-token", "severity": "critical",
     "body": re.compile(_GITHUB_APP_TOKEN),
     "pattern": _prefixed("ghs_", "[A-Za-z0-9_]", _GITHUB_APP_TOKEN)},
    # Pack 0.9.0. All of these stand before the shape-only rules below: a 32-, 40- or
    # 64-character run inside a key body or a token would be masked first, and the
    # rule for the whole value would then no longer match what is left.
    {"id": "private-key", "severity": "critical", "secret_group": 1,
     "pattern": re.compile(_PRIVATE_KEY)},
    {"id": "jwt", "severity": "high",
     "pattern": _prefixed("eyJ", "[A-Za-z0-9_-]", _JWT)},
    {"id": "slack-token", "severity": "high",
     "pattern": _prefixed("x(?:ox|app)", "[A-Za-z0-9]", _SLACK)},
    {"id": "google-api-key", "severity": "high",
     "pattern": _prefixed("AIza", "[A-Za-z0-9_-]", _GOOGLE)},
    {"id": "gitlab-token", "severity": "critical",
     "pattern": _prefixed("gl[a-z]", "[A-Za-z0-9]", _GITLAB)},
    {"id": "stripe-live-key", "severity": "critical",
     "pattern": _prefixed("[sr]k_live_", "[A-Za-z0-9_]", _STRIPE)},
    # Pack 0.15.11. Vendor keys known by their prefix.
    {"id": "npm-token", "severity": "critical",
     "body": re.compile(_NPM),
     "pattern": _prefixed("npm_", "[A-Za-z0-9_]", _NPM)},
    {"id": "pypi-token", "severity": "critical",
     "body": re.compile(_PYPI),
     "pattern": _prefixed("pypi-AgE", "[A-Za-z0-9_-]", _PYPI)},
    {"id": "databricks-token", "severity": "critical",
     "body": re.compile(_DATABRICKS),
     "pattern": _prefixed("dapi", "[A-Za-z0-9_]", _DATABRICKS)},
    {"id": "sendgrid-api-key", "severity": "critical",
     "body": re.compile(_SENDGRID),
     "pattern": _prefixed("SG\\.", "[A-Za-z0-9_]", _SENDGRID)},
    {"id": "google-oauth-client-secret", "severity": "critical",
     "body": re.compile(_GOOGLE_CLIENT_SECRET),
     "pattern": _prefixed("GOCSPX-", "[A-Za-z0-9_-]", _GOOGLE_CLIENT_SECRET)},
    {"id": "google-oauth-access-token", "severity": "high",
     "body": re.compile(_GOOGLE_ACCESS_TOKEN),
     "pattern": _prefixed("ya29\\.", "[A-Za-z0-9_-]", _GOOGLE_ACCESS_TOKEN)},
    {"id": "vault-token", "severity": "critical",
     "body": re.compile(_VAULT),
     "pattern": _prefixed("hv[sb]\\.", "[A-Za-z0-9_]", _VAULT)},
    {"id": "age-secret-key", "severity": "critical",
     "body": re.compile(_AGE_KEY),
     "pattern": _prefixed("AGE-SECRET-KEY-1", "[A-Za-z0-9]", _AGE_KEY)},
    {"id": "xai-api-key", "severity": "high",
     "body": re.compile(_XAI),
     "pattern": _prefixed("xai-", "[A-Za-z0-9_]", _XAI)},
    {"id": "openai-userless-key", "severity": "high",
     "body": re.compile(_OPENAI_USERLESS),
     "pattern": _prefixed("sk-None-", "[A-Za-z0-9_-]", _OPENAI_USERLESS)},
    {"id": "bearer-token", "severity": "high", "secret_group": 1,
     "pattern": re.compile(_BEARER)},
    {"id": "split-bearer-token", "severity": "high", "secret_group": 1,
     "pattern": re.compile(_SPLIT_BEARER)},
    {"id": "basic-auth-header", "severity": "critical", "secret_group": 1,
     "pattern": re.compile(_BASIC_AUTH)},
    {"id": "cookie-header", "severity": "high", "secret_group": 1,
     "pattern": re.compile(_COOKIE)},
    {"id": "telegram-bot-token", "severity": "critical", "secret_group": 1,
     "pattern": re.compile(_TELEGRAM)},
    {"id": "webhook-url-secret", "severity": "high", "secret_group": 1,
     "pattern": re.compile(_WEBHOOK_URL)},
    {"id": "curl-cookie", "severity": "high", "secret_group": 1,
     "pattern": _prefixed("curl", "[A-Za-z0-9_\\-]", _CURL_COOKIE)},
    {"id": "cookie-jar", "severity": "high", "secret_group": 2,
     "between": lambda m: _JAR_IN_LIST_RE if m["jar"] else _JAR_IN_OBJECT_RE,
     "pattern": re.compile(_COOKIE_JAR)},
    {"id": "curl-user-password", "severity": "high", "secret_group": 2,
     "pattern": _prefixed("curl", "[A-Za-z0-9_\\-]", _CURL_PASSWORD)},
    {"id": "mysql-password", "severity": "high", "secret_group": 2,
     "pattern": _prefixed("m(?:ysql|ariadb)", "[A-Za-z0-9_\\-]", _MYSQL_PASSWORD)},
    {"id": "sshpass-password", "severity": "high", "secret_group": 2,
     "pattern": _prefixed("sshpass", "[A-Za-z0-9_\\-]", _SSHPASS_PASSWORD)},
    {"id": "pgpass-line", "severity": "high", "secret_group": 1,
     "pattern": re.compile(_PGPASS)},
    {"id": "env-secret-value", "severity": "medium", "secret_group": 2,
     "pattern": re.compile(_ENV_SECRET)},
    {"id": "docker-auth", "severity": "high", "secret_group": 1,
     "pattern": re.compile(_DOCKER_AUTH)},
    {"id": "npmrc-auth", "severity": "high", "secret_group": 1,
     "pattern": re.compile(_NPMRC_AUTH)},
    {"id": "url-access-token", "severity": "high", "secret_group": 1,
     "pattern": re.compile(_URL_ACCESS_TOKEN)},
    {"id": "url-credential", "severity": "high", "secret_group": 1,
     "pattern": re.compile(_URL_CREDENTIAL)},
    {"id": "encoded-url-credential", "severity": "high", "secret_group": 4,
     "pattern": re.compile(_ENCODED_URL_CREDENTIAL)},
    # False-positive guard (pack 0.5.0, ADR-0261): a bare 40-character token that
    # is entirely lowercase hex is a SHA-1 -- a git commit id, a blob digest --
    # not a Cohere key. `git rev-parse HEAD` is an ordinary coding-agent tool
    # call, so without this guard every commit id in a capsule is destroyed.
    # A real Cohere key draws 40 characters from a 62-character alphabet; the
    # probability that one is all lowercase hex is (16/62)^40 ~ 1e-24, so the
    # recall cost is not measurable. Same reasoning as ADR-0125 below.
    {"id": "cohere-api-key", "severity": "high",
     "token": ("[A-Za-z0-9]", 40), "body": re.compile(_COHERE), "shape_only": True,
     "pattern": _guarded("[A-Za-z0-9]{40}", "[A-Za-z0-9]", _COHERE + r"(?![A-Za-z0-9])")},
    # False-positive guard (pack 0.2.1, ADR-0125): a bare 64-hex string that is
    # a capsule content address — prefixed "sha256:" (Artifact/MediaPart
    # content_hash) or "outputs/" (content-addressed blob ref) — is NOT a
    # Together API key. Real keys never carry those prefixes.
    # Kept for a bare value although current Together keys have a prefix (their own rule
    # above): `openssl rand -hex 32`, which our deployment guides use for passwords, prints
    # exactly this shape with no name beside it, and no other rule reads that. The cost is
    # that a bare SHA-256 is masked; write it as `sha256:<hex>`.
    {"id": "together-api-key", "severity": "high",
     "token": ("[0-9a-f]", 64), "body": re.compile(_TOGETHER), "shape_only": True,
     "pattern": _guarded("[0-9a-f]{64}", "[0-9a-f]", _TOGETHER + r"(?![0-9a-f])")},
    # False-positive guard (pack 0.5.0, ADR-0261): a bare 32-character token that
    # is entirely lowercase hex is an MD5 digest, not a Mistral key. Recall cost
    # is (16/62)^32 ~ 4e-19.
    # A second guard: an exception class name of 32 letters, which a captured
    # traceback holds. About 5e-12 of all 32-character keys read as one.
    {"id": "mistral-api-key", "severity": "high",
     "token": ("[A-Za-z0-9]", 32), "body": re.compile(_MISTRAL), "shape_only": True,
     "pattern": _guarded("[A-Za-z0-9]{32}", "[A-Za-z0-9]", _MISTRAL + r"(?![A-Za-z0-9])")},
    # ADR-0261. This rule previously matched a bare UUID. A Pinecone legacy key
    # IS a UUID and a NovaFabric run id IS a UUID: they are structurally
    # identical, so no pattern can separate them, and the old rule therefore
    # redacted every run, capsule and trace identifier it saw. For an evidence
    # system whose capsules are addressed by those identifiers that is the more
    # damaging error, so the rule now matches only Pinecone's prefixed formats
    # -- `pckey_` (current) and `pcsk_` (legacy) -- which are unambiguous.
    # Residual risk, stated rather than hidden: a pre-prefix bare-UUID Pinecone
    # key is NOT detected by this rule. Configure a custom rule if you still
    # issue them.
    {"id": "pinecone-api-key", "severity": "medium",
     "pattern": re.compile(r"pc(?:key|sk)_[A-Za-z0-9\-_]{16,120}")},
    # Pack 0.8.0: the password of a URL's userinfo (database DSNs, brokers, gateways
    # behind basic auth). Only the password is replaced. Last in the list, so a token
    # used as a password keeps its own rule's name. Except as said above, a
    # password cannot contain `/ ? #`, whitespace or a quote that ends the string around
    # it, which also keeps a match inside one URL and the scan linear: it starts at `://`
    # and cannot run past the next one. The greedy run ends at the last `@`. Group 1 is
    # set, and empty, for a web URL, group 2 for any other but an ssh one or a reference;
    # group 3 is the password.
    # `\uXXXX` is a non-ASCII character in a serialized stream. A value that is already
    # masked is not a password, and the colon inside a marker is not the one that ends a
    # user name: the user part takes a whole marker or none of it.
    {"id": "url-password", "severity": "high",
     "secret_group": 3,
     "pattern": re.compile(
         r"://(?<=[A-Za-z0-9+.\-]://)"
         # Not an IPv6 host, whose colons are not the one that ends a user name.
         rf"(?:(?!{_AT_SSH_SCHEME})(?!\[(?!REDACTED:))(?!{_REFERENCE})"
         rf"(?:{_AT_WEB_SCHEME}()|(?!{_AT_WEB_SCHEME})()))?"
         r"(?:[^\s:/?#\"<>\\\[]++"
         r"|\[REDACTED:[a-z0-9\-]{1,64}+(?::sha256:[0-9a-f]{8})?\]"
         r"|\[(?!REDACTED:[a-z0-9\-]{1,64}+(?::sha256:[0-9a-f]{8})?\]))*+:"
         r"(?!(?:\[REDACTED(?::[A-Za-z0-9:\-]+)?\]|\*+)@)"
         rf"((?(1){_LONG_WEB_PASSWORD}|(?(2){_LONG_PASSWORD}|(?!)))"
         r"|(?:[^\s/?#\"<>\\]|\\u[0-9a-fA-F]{4})"
         r"[^\s/?#\"<>\\]*(?:\\u[0-9a-fA-F]{4}[^\s/?#\"<>\\]*)*)"
         r"(?=@)"
     )},
    # A token alone as the userinfo of an http(s) URL. Alone there it looks like a
    # user name, so it must be long and mix letters with digits: `git@`, `alice@`
    # and every ssh URL stay. Bounded, and no `.`/`%`, which e-mail-like names use.
    {"id": "url-token-userinfo", "severity": "high",
     "secret_group": 1,
     "pattern": re.compile(
         r"://(?:(?<=(?i:http)://)|(?<=(?i:https)://))"
         r"(?=[A-Za-z_\-]{0,511}[0-9])(?=[0-9_\-]{0,511}[A-Za-z])"
         r"([A-Za-z0-9_\-]{20,512})(?=@)"
     )},
    {"id": "encoded-url-password", "severity": "high", "secret_group": 2,
     "pattern": re.compile(_ENCODED_URL_PASSWORD)},
    # After the rules that know a value, so that a known key keeps its own name.
    {"id": "password-field", "severity": "medium", "secret_group": 3,
     "pattern": re.compile(_PASSWORD_FIELD)},
    {"id": "credential-field", "severity": "medium", "secret_group": 3,
     "pattern": re.compile(_CREDENTIAL_FIELD)},
    {"id": "api-key-field", "severity": "medium", "secret_group": 3,
     "pattern": re.compile(_API_KEY_FIELD)},
    # Last: it reads a name only, so any rule that knows the value names it better.
    {"id": "named-secret-value", "severity": "medium",
     "secret_group": 1, "yields": True,
     # The start of a name is looked for once, not for each of the two forms.
     "pattern": re.compile(
         rf"{_NAME_START}(?:{_NAMED_HEAD}{_WIDE_VALUE_START}|{_ARROW_NAMED_VALUE})({_VALUE_TEXT})"
     )},
]

_PACK_RULES_HASH = "sha256:" + hashlib.sha256(
    "|".join(str(r["id"]) for r in _RULES).encode()
).hexdigest()

#: The pack version each later rule came with (the rest are older than 0.5.0). A capsule is
#: compared with the rules it was recorded with: see :func:`redact_json_strings`.
_RULE_SINCE: dict[str, tuple[int, ...]] = {
    **dict.fromkeys(
        ("aws-access-key-id", "aws-secret-access-key", "github-token",
         "github-fine-grained-pat"), (0, 7, 0)),
    "url-password": (0, 8, 0),
    **dict.fromkeys(
        ("private-key", "jwt", "bearer-token", "slack-token", "google-api-key",
         "gitlab-token", "stripe-live-key", "url-access-token"), (0, 9, 0)),
    "url-token-userinfo": (0, 10, 0),
    **dict.fromkeys(("groq-api-key", "perplexity-api-key"), (0, 11, 0)),
    "url-credential": (0, 12, 0),
    "together-prefixed-key": (0, 13, 0),
    "named-secret-value": (0, 14, 0),
    **dict.fromkeys(("encoded-url-credential", "encoded-url-password"), (0, 15, 0)),
    "password-field": (0, 15, 4),
    **dict.fromkeys(("credential-field", "split-bearer-token"), (0, 15, 6)),
    "split-api-key": (0, 15, 7),
    "api-key-field": (0, 15, 8),
    **dict.fromkeys(
        ("langsmith-api-key", "github-app-installation-token", "npm-token", "pypi-token",
         "databricks-token", "sendgrid-api-key", "google-oauth-client-secret",
         "google-oauth-access-token", "vault-token", "age-secret-key", "xai-api-key",
         "openai-userless-key", "basic-auth-header", "cookie-header", "telegram-bot-token",
         "webhook-url-secret", "curl-user-password", "mysql-password", "pgpass-line",
         "env-secret-value", "docker-auth", "npmrc-auth", "curl-cookie", "cookie-jar",
         "sshpass-password"), (0, 15, 11)),
}
#: The last pack that changed what an existing rule reads. Leaving out newer rules gives
#: exactly the rules of this pack and of later ones, and not those of an earlier one.
_LAST_CHANGED_RULE = (0, 15, 10)


def _pack_number(version: object) -> tuple[int, ...] | None:
    """``"0.13.2"`` as numbers; None for anything else."""
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,6}){2}", version):
        return None
    return tuple(int(part) for part in version.split("."))


def rules_newer_than(version: object) -> frozenset[str]:
    """The ids of the rules that pack *version* did not have; none when it is no version."""
    number = _pack_number(version)
    if number is None:
        return frozenset()
    return frozenset(rule for rule, since in _RULE_SINCE.items() if since > number)


def pack_can_be_repeated(version: object) -> bool:
    """Whether leaving out :func:`rules_newer_than` *version* gives the rules of that pack."""
    number = _pack_number(version)
    return number is None or number >= _LAST_CHANGED_RULE


_SCAN_TARGETS = [
    ("model-calls.jsonl", "model-call-messages"),
    ("tool-calls.jsonl", "tool-call-arguments"),
    ("trace.jsonl", "trace"),
    ("capsule.yaml", "capsule-yaml"),
    # ADR-0209 D5.1: every extended event stream the `novafabric.capture.record`
    # façade (or a default-path wiring) can populate with free text is scanned
    # at finalize like everything else — plus network_events / human_approvals,
    # which carry URLs and rationale text and were equally uncovered before.
    # Absent streams cost one stat() each; clean capsules are unchanged.
    ("file_events.jsonl", "file-events"),
    ("network_events.jsonl", "network-events"),
    ("human_approvals.jsonl", "human-approvals"),
    ("state_transitions.jsonl", "state-transitions"),
    ("memory_operations.jsonl", "memory-operations"),
    ("guardrail_events.jsonl", "guardrail-events"),
    ("evaluator_events.jsonl", "evaluator-events"),
    ("reranker_events.jsonl", "reranker-events"),
    ("vector_retrievals.jsonl", "vector-retrievals"),
    # A tool name, a reason or an argument summary can hold a secret. The generic
    # kind, so the secret-redaction schema's closed enum is unchanged.
    ("tool-permission-events.jsonl", "capsule-file"),
    # Identifiers are checked when a receipt is recorded; scanned again here like
    # every other stream, and reached by configured masking rules.
    ("gateway_receipts.jsonl", "capsule-file"),
]

# Public alias: the structured streams. The ADR-0135 masking pipeline walks these
# AND the artifact targets below -- the same set the built-in scanner walks (see
# ``iter_artifact_targets``) -- and the content index bounds its corpus by it.
SCAN_TARGETS: list[tuple[str, str]] = _SCAN_TARGETS

#: What a scan loads whole at any size, for a caller with a read limit. Any other file
#: over :data:`MAX_ARTIFACT_SCAN_BYTES` is read in windows.
STREAMS_READ_WHOLE = [name for name, _kind in _SCAN_TARGETS]

# ADR-0009 "Scanning targets": every byte written to the capsule is scanned, not
# only the structured streams above. These are the remaining files the ADR names.
# Kept separate from SCAN_TARGETS because that list is the content-index corpus
# bound (ADR-0204), which must not grow to raw stdout/stderr by accident.
ARTIFACT_SCAN_TARGETS: list[tuple[str, str]] = [
    ("env.lock", "env-lock"),
    ("assets.jsonl", "assets"),
    ("lineage.jsonl", "lineage"),
    # ADR-0321 amendment: written paths (never contents) and their digests. The
    # generic kind, so the secret-redaction schema's closed enum is unchanged.
    ("file-effects.json", "capsule-file"),
]
# Directories walked recursively (symlinks are never followed).
ARTIFACT_SCAN_DIRS: list[tuple[str, str]] = [
    ("inputs", "input-artifact"),
    ("outputs", "output-artifact"),
]
# Bounded work: an artifact larger than this is not read into memory. It is
# recorded in the proof as skipped (with the reason), never silently passed.
MAX_ARTIFACT_SCAN_BYTES = 64 * 1024 * 1024

# ADR-0009: binaries are scanned via string extraction (ASCII runs >= 8 chars).
# ESC, BEL and the two shift bytes do not end a run, so a sequence stays in it.
_BINARY_STRING_RE = re.compile(rb"[\x07\x0e\x0f\x1b\x20-\x7e]{8,}")
# The same with line breaks and tabs in it, for the two rules that read several lines: a
# key name with its value, and a private key (see ``_is_key_body``).
_BINARY_BLOCK_RE = re.compile(rb"[\x07\x09-\x0f\x1b\x20-\x7e]{8,}")
_BINARY_BLOCK_RULES = [r for r in _RULES if r["id"] in ("aws-secret-access-key", "private-key")]
_EMPTY_HASH = "sha256:" + hashlib.sha256(b"").hexdigest()
# A binary with a match is DROPPED, so only rules with a distinctive key prefix may
# decide it. The first three match any 40/32-char alphanumeric or 64-hex run -- e.g. a
# PDF's uppercase-hex /ID -- and would delete ordinary binaries (media blobs that
# model-calls.jsonl references by hash). They still apply to text artifacts, where
# a false positive only masks a string. The others know a name, not a key.
_BINARY_EXCLUDED_RULES = frozenset(
    {"cohere-api-key", "together-api-key", "mistral-api-key", "named-secret-value",
     "password-field", "credential-field", "api-key-field",
     "env-secret-value", "docker-auth", "npmrc-auth"}
)
# The rules allowed to DROP a file: on binary content, and on a file *name*. A path
# like `outputs/media/<64-hex>` must never be dropped by the bare-hex Together rule.
_DROP_RULES: list[dict[str, Any]] = [
    r for r in _RULES if r["id"] not in _BINARY_EXCLUDED_RULES
]
# The rules that go by a name: what a text file with a few bad bytes is read by as well. Not
# the shape-only ones, which match a digest or a run of pixels in a binary.
_NAME_RULES: list[dict[str, Any]] = [
    r for r in _RULES if r["id"] in _BINARY_EXCLUDED_RULES and not r.get("shape_only")
]

# Residual pass (ADR-0009 "every byte written to the capsule"): a file in the
# finished capsule that none of the lists above names is still rescanned, and is
# recorded under this kind. `capsule.yaml` is checked separately (it carries the
# digest map, so it is written last); `.seal/` does not exist yet; the proof is
# the output of the pass, not an input to it.
OTHER_FILE_KIND = "capsule-file"
_RESIDUAL_EXCLUDED: frozenset[str] = frozenset({"capsule.yaml", "redaction-proof.json"})
_RESIDUAL_EXCLUDED_DIRS: frozenset[str] = frozenset({".seal"})


class ResidualSecretError(Exception):
    """A supported secret pattern is still present in a finished capsule file.

    Raised by :meth:`SecretScannerV0.assert_manifest_clean`, the last gate before the
    manifest is written and sealed. Carries the file and the rule ids that fired,
    never the matched value -- this message is destined for a log.
    """

    def __init__(self, ref: str, rule_ids: list[str]) -> None:
        self.ref = ref
        self.rule_ids = sorted(set(rule_ids))
        super().__init__(
            f"{ref}: residual secret match after redaction (rules: {', '.join(self.rule_ids)})"
        )


def _sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


#: Rules whose match a person chose, so it can be guessed: a plain digest of it,
#: kept in the proof or in a ``hash`` replacement, would let a reader try candidates.
_GUESSABLE_RULES = frozenset(
    {"url-password", "url-token-userinfo", "url-credential", "secret-flag-value",
     "named-secret-value", "password-field", "credential-field", "api-key-field",
     "encoded-url-credential", "encoded-url-password", "basic-auth-header", "cookie-header",
     "curl-user-password", "mysql-password", "pgpass-line", "env-secret-value", "docker-auth",
     "npmrc-auth", "curl-cookie", "cookie-jar", "sshpass-password"}
)


@functools.cache
def _digest_key() -> bytes:
    """A key that lives only in this process and is never written."""
    return os.urandom(32)


def _match_digest(rule_id: str, matched: str) -> str:
    """Hex digest that stands for *matched* in the proof and in ``hash`` replacements.

    A fingerprint of a redacted value, never password storage: nothing here is kept
    to verify a login later. A machine-issued token keeps a plain SHA-256, so a key
    holder can test whether that key leaked (ADR-0009); its entropy makes the digest
    unguessable. A value a person chose is keyed with a per-process key that is never
    written, so a reader cannot test candidates. Changing either form changes the
    ``match_hash`` and markers already in capsules.
    """
    # A string can hold a lone surrogate (a name that is not UTF-8), and a scan must not raise.
    data = matched.encode(errors="surrogatepass")
    if rule_id in _GUESSABLE_RULES:
        return hmac.new(_digest_key(), data, hashlib.sha256).hexdigest()
    return hashlib.sha256(data).hexdigest()


def _holds_chosen_value(findings: list[dict[str, Any]]) -> bool:
    return any(f["rule_id"] in _GUESSABLE_RULES for f in findings)


def _withheld_digest(digest: str) -> str:
    """Stand for *digest*, the plain digest of bytes that held a value a person chose.

    As for ``match_hash`` (:func:`_match_digest`), nothing kept in the capsule may let a
    reader test candidates for such a value. Keyed with the same unwritten process key,
    over the digest so that a later pass, which no longer has the bytes, can withdraw
    one already recorded.
    """
    return "sha256:" + hmac.new(_digest_key(), digest.encode(), hashlib.sha256).hexdigest()


def _count_by_severity(findings: list[dict[str, Any]]) -> dict[str, int]:
    by_severity: dict[str, int] = {"critical": 0, "high": 0, "medium": 0, "low": 0, "info": 0}
    for f in findings:
        sev = str(f["severity"])
        if sev in by_severity:
            by_severity[sev] += 1
    return by_severity


def _fold_target(
    targets: list[dict[str, Any]],
    by_ref: dict[str, dict[str, Any]],
    target: dict[str, Any],
    findings: list[dict[str, Any]],
) -> bool:
    """Fold a rescan ``target`` into ``targets`` in place.

    A target already recorded keeps its ``hash_before_redaction`` (the original
    bytes -- ADR-0009 semantics), unless this pass found a chosen value there
    (:func:`_withheld_digest`); its ``hash_after_redaction`` moves to the bytes
    as rescanned and ``findings_count`` grows by ``len(findings)``. An unrecorded
    one is appended. Returns True when a recorded target's bytes had changed
    since its scan with nothing found now -- a clean rewrite, e.g. by a masker.
    """
    ref = str(target["ref"])
    prior = by_ref.get(ref)
    if prior is None:
        targets.append(target)
        by_ref[ref] = target
        return False
    new_findings = len(findings)
    if _holds_chosen_value(findings):
        prior["hash_before_redaction"] = _withheld_digest(prior["hash_before_redaction"])
    reconciled = (
        new_findings == 0
        and prior["hash_after_redaction"] != target["hash_after_redaction"]
    )
    if new_findings:
        prior["findings_count"] = int(prior["findings_count"]) + new_findings
        prior["binary"] = bool(prior["binary"]) or bool(target["binary"])
    prior["hash_after_redaction"] = target["hash_after_redaction"]
    return reconciled


#: Proof fields that name a capsule path. They are judged by the anchored rules
#: only, as file names are (``_name_findings``): a generic rule would mask a
#: legitimate hex/alnum file name here while the same name stays a key of
#: ``evidence_digests``, and the proof would stop naming the file it scanned.
_PATH_FIELDS: frozenset[str] = frozenset({"ref", "target_ref"})
#: The rule id a marker names.
_MARKED_RULE_RE = re.compile(r"\[REDACTED:([a-z0-9\-]{1,64}+)")


_AWS_NAME_AT_END = re.compile(_AWS_NAME + r"\Z")


def _naming(key: Any, previous: tuple[Any, Any] | None) -> str | None:
    """What names the value under *key*: the key, or for a ``value`` field the AWS secret
    key name that the field before it holds (``{"name": …, "value": …}``), as the rule
    reads the stored line.
    """
    if not isinstance(key, str):
        return None
    if key in ("value", "Value") and previous is not None and previous[0] in ("name", "Name"):
        held = previous[1]
        if isinstance(held, str) and _AWS_NAME_AT_END.search(held):
            return held
    return key


def _mask_password_field(
    key: Any, value: Any, strategy_for: Callable[[str], str],
    without: frozenset[str] = frozenset(),
) -> Any:
    """*value*, already redacted on its own, as ``password-field``, ``credential-field`` or
    ``api-key-field`` leaves it under *key*.
    """
    if not (isinstance(key, str) and isinstance(value, str)):
        return value
    shape = _PASSWORD_VALUE_RE
    if _PASSWORD_KEY_RE.search(key):
        rule_id = "password-field"
    elif _CREDENTIAL_KEY_RE.search(key) and not _BRACED_NAME_RE.fullmatch(value):
        rule_id = "credential-field"
    elif _API_KEY_KEY_RE.search(key):
        rule_id, shape = "api-key-field", _API_KEY_VALUE_RE
    else:
        return value
    if rule_id in without or not shape.fullmatch(value):
        return value
    return _replacement(rule_id, strategy_for(rule_id), value)


def _mask_named_lines(
    value: Any, strategy_for: Callable[[str], str], masked: list[tuple[str, str]]
) -> Any:
    """*value* with each string masked that the line ``key: value`` still names as a secret.

    Redacted one string at a time, a value with a space or a quote in it never meets its key
    name. :meth:`SecretScannerV0.assert_manifest_clean` reads the serialized text, where the two
    stand together, and refuses to seal. Appends ``(rule_id, secret)`` to *masked*.
    """
    from novafabric import _fast_yaml  # noqa: PLC0415

    if isinstance(value, list):
        return [_mask_named_lines(v, strategy_for, masked) for v in value]
    if not isinstance(value, dict):
        return value
    out: dict[Any, Any] = {}
    for key, item in value.items():
        rules = (
            scan_text_rule_ids(_fast_yaml.dump({key: item}))
            if isinstance(key, str) and isinstance(item, str)
            else []
        )
        if not rules:
            out[key] = _mask_named_lines(item, strategy_for, masked)
            continue
        # A value that only its key names was chosen by a person: never a plain digest of it.
        rule_id = next((r for r in rules if r in _GUESSABLE_RULES), "named-secret-value")
        masked.append((rule_id, item))
        out[key] = _replacement(rule_id, strategy_for(rule_id), item)
    return out


#: A key, or the name beside a ``value``, under which a manifest holds passwords.
_PASSWORD_HOLDER_RE = re.compile(_PASSWORD_WORD + r"(?i:s)?\Z")
#: What a password may be wrapped in, or start with, that keeps the rules from reading it.
_PASSWORD_WRAPPING = " \t\r\n\"'`{"
_MASKED_ALREADY_RE = re.compile(_MARKERS + r"""[\s"'`}]*+""")


def _is_held_password(text: str) -> bool:
    """Whether *text*, without its wrapping, is masked when it stands under a password key."""
    from novafabric import _fast_yaml  # noqa: PLC0415

    core = text.lstrip(_PASSWORD_WRAPPING)
    if _MASKED_ALREADY_RE.fullmatch(core):
        return False
    return bool(_PASSWORD_VALUE_RE.match(core)) or bool(
        scan_text_rule_ids(_fast_yaml.dump({"password": core}))
    )


#: A key, or the name beside a ``value``, that ends in a secret's name.
_SECRET_HOLDER_RE = re.compile(_SECRET_NAME + r"\Z")


def _is_held_secret(name: str, text: str) -> bool:
    """Whether *text*, without its wrapping, is masked in the line ``name: text``."""
    from novafabric import _fast_yaml  # noqa: PLC0415

    core = text.lstrip(_PASSWORD_WRAPPING)
    if _MASKED_ALREADY_RE.fullmatch(core):
        return False
    return bool(scan_text_rule_ids(_fast_yaml.dump({name: core})))


#: A name beside a ``value``, or before it in a list of two: a secret's name, an
#: environment variable one (``DB_PASS``, ``SIGNING_KEY``) or a cookie header's.
_PAIR_HOLDER_RE = re.compile(
    rf"(?:{_SECRET_NAME}|{_ENV_SECRET_NAME}|(?i:(?:set-)?cookie))\Z"
)
#: No name the pattern above reads is longer than this, its look-behinds included.
_PAIR_NAME_TAIL = 256


def _names_a_pair_secret(name: str) -> bool:
    """Whether *name*, beside or before a value, says that the value is a secret."""
    return _PAIR_HOLDER_RE.search(name[-_PAIR_NAME_TAIL:]) is not None


#: The first of a list of two that can be a name: no command line flag, no sentence.
_LISTED_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.\-]{0,63}+")
#: A piece of an identifier: lower-case words with digits between them and at most one
#: after (``sha256sum1``), one long capitalised word, or a version or a count (``v3``,
#: ``90d``).
_NAME_PIECE = (
    r"(?:[a-z]{2,}+(?:[0-9]{1,4}+[a-z]{2,}+){0,2}+[0-9]?+"
    r"|[A-Z][a-z]{8,}+[0-9]?+"
    r"|v?+[0-9]{1,4}+[a-z]?+)"
)
#: Such pieces joined by ``- _ . /``: a field, a model or a setting (``email_address2``,
#: ``kubernetes.io/tls-v1``), which a list of two holds far more often than a secret.
_IDENTIFIER_RE = re.compile(rf"{_NAME_PIECE}(?:[-_./]{_NAME_PIECE})*+")


def _is_listed_secret(items: list[Any]) -> bool:
    """Whether *items* is ``[name, value]`` with a secret's name and its secret.

    A list of field names reads the same (``["password", "password2"]``), so the value
    must not repeat the name or read as an identifier and, unless the name is a cookie
    header's, must have the length and the mix of a password. A password that reads as
    an identifier therefore stays in a bare list.
    """
    if len(items) != 2 or not all(isinstance(item, str) for item in items):
        return False
    name, text = items
    if not (_LISTED_NAME_RE.fullmatch(name) and _names_a_pair_secret(name)):
        return False
    if name.lower() in text.lower() or _IDENTIFIER_RE.fullmatch(text):
        return False
    if not name.lower().endswith("cookie") and not _PASSWORD_VALUE_RE.match(text):
        return False
    return _is_held_secret(name, text)


def _mask_held_secrets(
    value: Any, replace: Callable[[str, str], str], held: bool = False, under: str | None = None,
    argv: bool = False,
) -> Any:
    """*value* with the secrets masked that a manifest holds in a shape no rule reads.

    A rule reads one string, or the line ``key: value``. It meets none of: a list or an
    object under a secret's name, ``{name: API_TOKEN, value: …}``, ``["password", …]``, and
    a password that starts with a space, a quote or ``{``. *held* says that *value* stands
    where a password does, *under* names the secret that holds it, *argv* that it is a
    command line, which is no pair. *replace* takes the rule id and the secret.
    """
    if isinstance(value, str):
        if held and _is_held_password(value):
            return replace("password-field", value)
        if under is not None and _is_held_secret(under, value):
            return replace("named-secret-value", value)
        return value
    if isinstance(value, list):
        if not argv and under is None and _is_listed_secret(value):
            return [value[0], replace("named-secret-value", value[1])]
        return [_mask_held_secrets(v, replace, held, under) for v in value]
    if not isinstance(value, dict):
        return value
    names = [
        item for key, item in value.items()
        if str(key).lower() in ("name", "key") and isinstance(item, str)
    ]
    password_pair = any(_PASSWORD_HOLDER_RE.search(item) for item in names)
    pair = next((item for item in names if _names_a_pair_secret(item)), None)
    out: dict[Any, Any] = {}
    for key, item in value.items():
        is_value = str(key).lower() == "value"
        password = isinstance(key, str) and bool(
            _PASSWORD_HOLDER_RE.search(key) or (is_value and (held or password_pair))
        )
        name = under
        if isinstance(key, str) and _SECRET_HOLDER_RE.search(key):
            name = key
        elif is_value and pair is not None:
            name = pair
        out[key] = _mask_held_secrets(item, replace, password, name, key in _ARGV_KEYS)
    return out


def _redact_strings(
    value: Any, *, anchored_only: bool = False, name: str | None = None,
    without: frozenset[str] = frozenset(),
) -> tuple[Any, int]:
    """Mask every rule match in every string (keys included) of a JSON-like value.

    *name* is what precedes *value* in the structure: its mapping key, or the list
    item before it. The rules named in *without* are not applied. Returns
    ``(new_value, number_of_strings_changed)``; the input is not mutated.
    """
    if isinstance(value, str):
        rules = _DROP_RULES if anchored_only else _RULES
        if without:
            rules = [rule for rule in rules if rule["id"] not in without]
        new = value
        if name is not None:
            new = _redact_named(name, value, lambda _id: "mask", without)
        new = _redact(new, rules, lambda _id: "mask")
        return new, int(new != value)
    if isinstance(value, dict):
        out: dict[Any, Any] = {}
        changed = 0
        before: tuple[Any, Any] | None = None
        for k, v in value.items():
            new_k, ck = _redact_strings(k, without=without)
            new_v, cv = _redact_strings(
                v,
                anchored_only=anchored_only or k in _PATH_FIELDS,
                name=_naming(k, before),
                without=without,
            )
            before = (k, v)
            if not (anchored_only or k in _PATH_FIELDS):
                masked = _mask_password_field(k, new_v, lambda _id: "mask", without)
                if masked is not new_v:
                    cv = max(cv, 1)  # a nested value keeps its own count
                new_v = masked
            # Two keys can mask to the same string: number them, never overwrite.
            base, n = new_k, 2
            while new_k in out:
                new_k, n = f"{base}~{n}", n + 1
            out[new_k] = new_v
            changed += ck + cv
        return out, changed
    if isinstance(value, list):
        items: list[Any] = []
        changed = 0
        previous: Any = None
        for v in value:
            new_v, cv = _redact_strings(
                v,
                anchored_only=anchored_only,
                name=previous if isinstance(previous, str) else None,
                without=without,
            )
            previous = v
            items.append(new_v)
            changed += cv
        return items, changed
    return value, 0


def _mask_argv_lists(value: Any, strategy: str, found: list[tuple[str, str]],
                     key: Any = None) -> Any:
    """*value* with the secret flag values masked in every argument vector in it, at any
    depth. Appends ``(secret, marker)`` to *found*.
    """
    if isinstance(value, dict):
        return {k: _mask_argv_lists(v, strategy, found, k) for k, v in value.items()}
    if not isinstance(value, list):
        return value
    if key in _ARGV_KEYS and all(isinstance(v, str) for v in value):
        masked, more, _ = _mask_flag_values(value, strategy)
        found.extend(more)
        return masked
    return [_mask_argv_lists(v, strategy, found) for v in value]


def mask_named_values(value: Any) -> Any:
    """*value*, a manifest no scanner has read, with what only a flag or a name beside it
    marks as a secret masked, as :meth:`SecretScannerV0.redact_manifest` masks it.

    It is for the finalization-failure path, so it records no findings.
    """
    value = _mask_argv_lists(value, "mask", [])
    value, _ = _redact_strings(value)
    value = _mask_named_lines(value, lambda _id: "mask", [])
    return _mask_held_secrets(value, lambda rule_id, _secret: f"[REDACTED:{rule_id}]")


def _is_regular_file(path: Path) -> bool:
    """Whether *path* is a regular file; a link to one is not.

    Raises OSError when that cannot be told (its folder cannot be searched):
    ``Path.is_file`` answers False to that from Python 3.14.
    """
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False


def iter_artifact_targets(
    capsule_dir: Path, unreadable: Callable[[Path], object] | None = None
) -> Iterator[tuple[Path, str, str]]:
    """``(path, ref, kind)`` for every ADR-0009 artifact target present in a capsule.

    The fixed files of :data:`ARTIFACT_SCAN_TARGETS`, then every regular file under
    :data:`ARTIFACT_SCAN_DIRS`, sorted. Symlinks are never followed or yielded. One
    enumeration shared by the built-in scanner and the ADR-0135 masking pipeline, so
    the two cannot walk different sets.

    *unreadable* is told of each folder that cannot be listed or searched. Without it
    such a folder is passed over, or its files raise.
    """
    for filename, kind in ARTIFACT_SCAN_TARGETS:
        path = capsule_dir / filename
        if path.is_file() and not path.is_symlink():
            yield path, filename, kind
    for dirname, kind in ARTIFACT_SCAN_DIRS:
        root = capsule_dir / dirname
        if not root.is_dir() or root.is_symlink():
            continue
        found: list[Path] = []
        def _not_listed(exc: OSError, root: Path = root) -> None:
            if unreadable is not None:
                unreadable(Path(exc.filename or root))

        for dirpath, dirnames, filenames in os.walk(root, onerror=_not_listed, followlinks=False):
            dirnames.sort()
            for name in filenames:
                path = Path(dirpath) / name
                try:
                    if _is_regular_file(path):
                        found.append(path)
                except OSError:  # listed, but the folder cannot be searched
                    if unreadable is None:
                        raise
                    unreadable(Path(dirpath))
        for path in sorted(found):
            yield path, path.relative_to(capsule_dir).as_posix(), kind


def _regular_files(
    capsule_dir: Path, unreadable: Callable[[Path], object] | None = None
) -> list[Path]:
    """Every regular file of a capsule outside ``.seal/``, sorted; no link is followed.

    *unreadable* is told of each folder that cannot be listed or searched. Without it
    such a folder is passed over, or its files raise.
    """
    found: list[Path] = []

    def _not_listed(exc: OSError) -> None:
        if unreadable is not None:
            unreadable(Path(exc.filename or capsule_dir))

    for dirpath, dirnames, filenames in os.walk(
        capsule_dir, onerror=_not_listed, followlinks=False
    ):
        if Path(dirpath) == capsule_dir:
            dirnames[:] = [d for d in dirnames if d not in _RESIDUAL_EXCLUDED_DIRS]
        dirnames.sort()
        for name in filenames:
            path = Path(dirpath) / name
            try:
                if _is_regular_file(path):
                    found.append(path)
            except OSError:  # listed, but the folder cannot be searched
                if unreadable is None:
                    raise
                unreadable(Path(dirpath))
    return sorted(found)


def _is_pii_manifest(path: Path) -> bool:
    """Whether *path* is in the form of the ``--pii-subject`` stage's redaction manifest.

    The stage writes it after the maskers, so a file of the name that they meet is the
    workload's unless it reads exactly as one (a recovered capture that got that far).
    """
    from novafabric.compliance.pii.manifest import (  # noqa: PLC0415
        RedactionManifest,
        RedactionManifestEntry,
    )

    try:
        if path.stat().st_size > MAX_ARTIFACT_SCAN_BYTES:
            return False
        data = json.loads(path.read_bytes())
        manifest = RedactionManifest.model_validate(data)
    except (OSError, ValueError, RecursionError):
        return False
    fields = set(RedactionManifestEntry.model_fields)
    return (
        set(data) == set(RedactionManifest.model_fields)
        and bool(manifest.entries)
        and all(set(entry) <= fields for entry in data["entries"])
        and all(
            re.fullmatch(r"sha256:[0-9a-f]{64}", entry.subject_id_hmac)
            for entry in manifest.entries
        )
    )


def _is_own_record(path: Path, ref: str) -> bool:
    """Whether *ref* is NovaFabric's own file, which the maskers do not read.

    The manifest is masked as a mapping before it is written; the proof, the redaction
    manifest (:func:`_is_pii_manifest`) and the replay policy are composed here; a
    workload's hook and capture-health
    reports are read and removed before the seal; and the hook loader is known by its
    bytes, so a file the workload put in its place is read like any other.
    """
    from novafabric.capture.workload_health import WORKLOAD_HEALTH_PREFIX  # noqa: PLC0415
    from novafabric.capture.workload_hooks import HOOKS_PREFIX  # noqa: PLC0415
    from novafabric.runners._sitecustomize import HOOK_LOADER  # noqa: PLC0415

    if ref in _RESIDUAL_EXCLUDED or ref == "replay.yaml":
        return True
    if ref == "redaction_manifest.json":
        return _is_pii_manifest(path)
    if ref.startswith((WORKLOAD_HEALTH_PREFIX, HOOKS_PREFIX)) and ref.endswith(".json"):
        return "/" not in ref
    if ref != "sitecustomize.py":
        return False
    loader = HOOK_LOADER.encode()
    try:
        return path.stat().st_size == len(loader) and path.read_bytes() == loader
    except OSError:
        return False


def iter_other_targets(
    capsule_dir: Path, unreadable: Callable[[Path], object] | None = None
) -> Iterator[tuple[Path, str, str]]:
    """``(path, ref, kind)`` for every other file the capsule keeps.

    What no list names and :func:`iter_artifact_targets` does not walk: a job
    scheduler's log files, the kept job script, anything the workload wrote into the
    capsule directory. The maskers read these too, so that no file a capsule keeps
    goes round them.
    """
    listed = {name for name, _ in (*_SCAN_TARGETS, *ARTIFACT_SCAN_TARGETS)}
    walked = {name for name, _ in ARTIFACT_SCAN_DIRS}
    for path in _regular_files(capsule_dir, unreadable):
        ref = path.relative_to(capsule_dir).as_posix()
        top, slash, _rest = ref.partition("/")
        if ref in listed or (slash and top in walked) or _is_own_record(path, ref):
            continue
        yield path, ref, OTHER_FILE_KIND


_VALID_STRATEGIES = {"mask", "hash", "drop"}


def _replacement(rule_id: str, strategy: str, matched: str) -> str:
    if strategy == "mask":
        return f"[REDACTED:{rule_id}]"
    if strategy == "hash":
        first8 = _match_digest(rule_id, matched)[:8]
        return f"[REDACTED:{rule_id}:sha256:{first8}]"
    if strategy == "drop":
        return ""
    raise ValueError(f"unknown strategy: {strategy!r}")


# ``\a`` is how YAML writes the BEL that ends a terminal title sequence.
_ESCAPE_RE = re.compile(r"\\(?:u[0-9a-fA-F]{4}|[abfnrt])")
_LONGEST_ESCAPE = len("\\u0000")


def _after_escape(text: str, start: int) -> int:
    """The end of the escape sequence that covers ``text[start]``, else ``start``.

    A token rule can match from the ``n`` of a ``\\n``; replacing from there would
    leave a lone backslash and an unparseable line.
    """
    for i in range(start - 1, max(-1, start - _LONGEST_ESCAPE), -1):
        if text[i] != "\\":
            continue
        run_start = i
        while run_start > 0 and text[run_start - 1] == "\\":
            run_start -= 1
        if (i - run_start) % 2:
            return start  # an escaped backslash, not the start of an escape
        escape = _ESCAPE_RE.match(text, i)
        return escape.end() if escape and escape.end() > start else start
    return start


def _secret_span(rule: dict[str, Any], m: re.Match[str]) -> tuple[int, str]:
    """``(offset, secret)`` of a match: the rule's ``secret_group``, else the whole match."""
    group = int(rule.get("secret_group", 0))
    start = _after_escape(m.string, m.start(group))
    return start, m.string[start : m.end(group)]


def _secret_spans(rule: dict[str, Any], m: re.Match[str]) -> list[tuple[int, str]]:
    """Each ``(offset, secret)`` of a match to replace.

    That is :func:`_secret_span`, cut where ``rule["between"]`` finds what stays.
    """
    start, secret = _secret_span(rule, m)
    if "between" not in rule:
        return [(start, secret)]
    end = start + len(secret)
    parts: list[tuple[int, str]] = []
    for kept in rule["between"](m).finditer(m.string, start, end):
        parts.append((start, m.string[start : kept.start()]))
        start = kept.end()
    parts.append((start, m.string[start:end]))
    return [(at, part) for at, part in parts if part]


#: One redaction: ``(start, end, rule, secret)`` -- the span of the text to
#: replace, and the secret in it with any control sequence taken out.
_Match = tuple[int, int, dict[str, Any], str]


def _run_spans(
    view: View, token_class: str, length: int, body: re.Pattern[str], *, shape_only: bool
) -> Iterator[tuple[int, int]]:
    """Tokens of *length* whose two ends are each a run edge or a removal.

    For a *shape_only* rule a cursor movement ends the run: it has no prefix to
    tell a key from words that the movement set apart.
    """
    for run in re.finditer(f"{token_class}{{{length},}}", view.text):
        moves = list(view.moves_between(*run.span())) if shape_only else []
        for start, end in itertools.pairwise([run.start(), *moves, run.end()]):
            if end - start < length:
                continue
            edges = {start, end, _after_escape(view.text, start)}
            # Not a set of every seam: a text of back-to-back sequences has one per few bytes.
            candidates = heapq.merge(sorted(edges), view.seams_between(start, end))
            last = -1
            for at in candidates:
                if at + length > end:
                    break
                if at == last:
                    continue
                last = at
                far = at + length
                is_end = far in edges or (start < far < end and view.is_seam(far))
                if is_end and body.fullmatch(view.text, at, far):
                    yield at, far


#: How far back from a match's end a swallowed token can start.
_SWALLOW_WINDOW = 64


def _joined_matches(pattern: re.Pattern[str], view: View) -> Iterator[re.Match[str]]:
    """Matches in the view, and those at a removal that an earlier one ran into.

    Two tokens joined by a removal read as one word: a match on the first can
    take the head of the second (``...ghp`` of ``ghp_``) and hide it.
    """
    visited: set[int] = set()  # each start is tried once, or chains repeat
    for first in pattern.finditer(view.text):
        visited.add(first.start())
        pending = [first]
        while pending:
            m = pending.pop()
            yield m
            low = max(m.start(), m.end() - _SWALLOW_WINDOW)
            for at in view.seams_between(low, m.end() + 1):
                if at in visited:
                    continue
                visited.add(at)
                inner = pattern.match(view.text, at)
                if inner is not None and inner.end() > m.end():
                    pending.append(inner)
                    break


def _view_spans(rule: dict[str, Any], view: View) -> Iterator[tuple[int, int, int, int]]:
    """``(start, end, first, last)`` of one rule's secrets in the view, in view offsets.

    ``first`` and ``last`` bound the whole match, key name and gap included: a removal
    anywhere in it is what makes the match one to replace, not only one in the secret.
    """
    text = view.text
    group = int(rule.get("secret_group", 0))
    shape_only = bool(rule.get("shape_only"))
    for m in _joined_matches(rule["pattern"], view):
        if not (shape_only and view.moves_between(*m.span())):
            for at, secret in _secret_spans(rule, m):
                yield at, at + len(secret), m.start(), m.end()
    if "token" in rule:
        token_class, length = rule["token"]
        runs = _run_spans(view, token_class, length, rule["body"], shape_only=shape_only)
        for start, end in runs:
            yield start, end, start, end
    elif "after" in rule:  # anchored by its context; the end is the boundary
        for m in rule["body"].finditer(text):
            end = m.end(group)
            if view.is_seam(end) or rule["after"].match(text, end):
                yield m.start(group), end, m.start(), m.end()
    elif "body" in rule:  # no boundary at the end, and at the start only a removal
        for m in _joined_matches(rule["body"], view):
            if view.is_seam(m.start()):
                yield m.start(group), m.end(group), m.start(), m.end()
        reached = 0
        for at in view.seams:
            # Only github_pat_ runs on across a later prefix; a start whose
            # prefix an earlier match holds would only repeat its tail.
            if at + len("github_pat_") <= reached:
                continue
            found = rule["body"].match(text, at)
            if found is not None:
                reached = found.end()
                yield found.start(group), found.end(group), found.start(), found.end()


def _sequence_matches(text: str, rules: list[dict[str, Any]]) -> list[_Match]:
    """Matches that involve a control sequence, overlapping ones merged.

    Every rule is matched on the original text before anything is replaced: a
    generic rule that matched one fragment of a split token first would leave the
    rest of it in clear. A merged match carries the rule of its longest match in
    the view.
    """
    seen = views(text)
    if not seen:
        return []
    spans: list[tuple[int, int, int, bool]] = []  # start, end, rule index, involved
    # A rule that yields comes after the others, on the text they left, as in a text without
    # sequences: a colour code elsewhere in the line must not change which rule names a value.
    left: set[tuple[int, int]] = set()
    for view in seen:
        for index, rule in enumerate(rules):
            checkpoint()
            for start, end, first, last in _view_spans(rule, view):
                where, involved = view.span(start, end), view.touches(first, last)
                if rule.get("yields") and not involved:
                    left.add(where)
                else:
                    spans.append((*where, index, involved))
    if not any(span[3] for span in spans):
        return []
    for index, rule in enumerate(rules):
        checkpoint()
        for m in rule["pattern"].finditer(text):
            for start, secret in _secret_spans(rule, m):
                end = start + len(secret)
                if not (rule.get("yields") and (start, end) in left):
                    spans.append((seen[0].past_sequence(start, end), end, len(rules), False))
    spans.sort()
    clusters: list[list[tuple[int, int, int, bool]]] = []
    reach = 0
    for span in spans:
        if not clusters or span[0] >= reach:
            clusters.append([])
        clusters[-1].append(span)
        reach = max(reach, span[1])
    out: list[_Match] = []
    for cluster in clusters:
        # A cluster with no match of the view is left to the pass on the text as
        # written. One with a view match is replaced here even when it touches no
        # removal: a neighbour's replacement would change what its rule sees (a
        # key that took the start of ``https`` leaves ``]://``, which is no URL).
        if not any(span[2] < len(rules) for span in cluster):
            continue
        # A shape rule can take the letter of the escape before it (``\n``, ``\a``).
        start = _after_escape(text, cluster[0][0])
        end = max(span[1] for span in cluster)
        # Raw matches carry len(rules): they widen a match but never name it.
        label = min((s for s in cluster if s[2] < len(rules)), key=lambda s: (s[0] - s[1], s[2]))[2]
        out += [
            (first, last, rules[label], strip_sequences(text[first:last]))
            for first, last in _within_strings(text, start, end)
        ]
    # Alone, a rule that yields cannot tell that another one reads more of such a value.
    for rule in rules if out and len(rules) > 1 else []:
        if rule.get("yields"):
            out += _after_a_taken_name(rule, text, out)
    return sorted(out, key=lambda match: match[0])


#: The quote that ends a JSON string, the punctuation after it and the quote that opens the
#: next. A string holds no bare quote, so no secret goes on over one; a control sequence can
#: (`\\u009b","p` reads as one).
_STRING_END_RE = re.compile(
    r"""(?<!\\)(?:\\\\)*+("(?:[ \t]*+[,:{}\[\]])++[ \t]*+"?)"""
)


def _within_strings(text: str, start: int, end: int) -> Iterator[tuple[int, int]]:
    """``text[start:end]`` without the ends of the JSON strings in it, so that replacing
    what is left keeps a record readable. All but that punctuation is still replaced.
    """
    for m in _STRING_END_RE.finditer(text, start, end):
        if start < m.start(1):
            yield start, m.start(1)
        start = m.end(1)
    if start < end:
        yield start, end


#: How far before the end of a match a name can start that runs on over that end.
_TAKEN_NAME_CHARS = 32


def _after_a_taken_name(rule: dict[str, Any], text: str, taken: list[_Match]) -> list[_Match]:
    """Values of *rule* whose name is inside a match of *taken*, and which are not.

    A key can run on into the next name, also over a removal
    (``ghp_...ESC[0mAPI_TOKEN="value"``). With that name replaced, no later pass would find
    the value.
    """
    pattern = rule["pattern"]
    starts = sorted(start for start, _end, _rule, _secret in taken)
    found: dict[int, re.Match[str]] = {}
    for start, end, _rule, _secret in taken:
        # A value ends where the next match starts, so no text is read twice.
        following = bisect.bisect_left(starts, end)
        limit = starts[following] if following < len(starts) else len(text)
        for at in range(max(start, end - _TAKEN_NAME_CHARS), end):
            m = pattern.match(text, at, limit)
            if m is not None and m.start(1) >= end:
                found.setdefault(m.start(1), m)
                break
    return [
        (*m.span(1), rule, m.group(1))
        for m in _left_by_others(pattern, (found[at] for at in sorted(found)), taken)
    ]


#: Bounded work. A text over ``_SCAN_SMALL_CHARS`` is scanned in pieces cut after
#: whitespace, each of at most ``_SCAN_PIECE_CHARS`` and ``_SCAN_SEQUENCE_CAP``
#: control sequences; what the scanner keeps for a piece (about 240 bytes for each
#: sequence, measured in the worst case) is then bounded whatever the text's size.
#: A piece that cannot be cut inside those limits -- a run of non-whitespace with
#: more than ``_SCAN_SEQUENCE_HARD`` sequences, or one over ``_SCAN_RUN_CHARS``
#: that holds any -- is not scanned: it is replaced whole by a ``scan-limit``
#: marker. Nothing is passed on unscanned. A text of at most ``_SCAN_SMALL_CHARS``
#: has at most that many sequences (one character each), so it is never cut.
_SCAN_PIECE_CHARS = 1 << 20
_SCAN_SEQUENCE_CAP = 64_000
_SCAN_SEQUENCE_HARD = 2 * _SCAN_SEQUENCE_CAP
_SCAN_SMALL_CHARS = _SCAN_SEQUENCE_HARD
_SCAN_RUN_CHARS = 4 << 20
#: How far from a cut a match can reach: a match that crosses a cut holds whitespace,
#: and only a key name and its value are apart by more than a few characters.
_SCAN_OVERLAP_CHARS = 32 * 1024
_SCAN_LIMIT_ID = "scan-limit"
#: What a replaced piece is reported as. Not a pack rule: it has no pattern.
_SCAN_LIMIT_RULE: dict[str, Any] = {"id": _SCAN_LIMIT_ID, "severity": "high"}
_CUT_CHARS = " \n\t\r\f\v"


def _limit_secret(start: int, end: int) -> str:
    """What stands for a refused piece where a secret is hashed: its size, not a copy of it."""
    return f"{end - start} characters"


def _utf8_length(text: str, start: int, end: int) -> int:
    """``len(text[start:end].encode())`` without a copy of the whole span.

    A byte that was not UTF-8 counts as the one byte it was (``surrogateescape``).
    """
    step = max(1, _SCAN_PIECE_CHARS)
    return sum(
        len(text[at : min(end, at + step)].encode(errors="surrogateescape"))
        for at in range(start, end, step)
    )


def _pieces(text: str) -> Iterator[tuple[int, int, bool]]:
    """``(start, end, over_limit)`` pieces that tile *text*.

    A cut follows whitespace and falls inside no match (a key name stays with its
    value), so a rule sees what it sees in the whole text. What follows a key name
    after a gap too long to match is a piece of its own, refused.
    """
    pos = 0
    try:
        gaps = _long_gaps(text)
    except RecursionError:  # too deep in the caller's stack to compile the pattern
        yield 0, len(text), True  # not searched, so refused whole; the next call may compile it
        return
    for gap in gaps:
        yield from _cut(text, pos, gap.start(1))
        yield gap.start(1), gap.end(), True
        pos = gap.end()
    yield from _cut(text, pos, len(text))


def _cut(text: str, lo: int, hi: int) -> Iterator[tuple[int, int, bool]]:
    """:func:`_pieces` for ``text[lo:hi]``, which holds no refused gap."""
    if hi - lo <= _SCAN_SMALL_CHARS:
        if hi > lo or hi == len(text) == 0:
            yield lo, hi, False
        return
    pos = lo
    while pos < hi:
        checkpoint()
        stop = min(hi, pos + _SCAN_PIECE_CHARS)
        budget = sequence_limit(text, pos, stop, _SCAN_SEQUENCE_CAP)
        if budget is None and stop == hi:
            end = hi
        else:
            limit = stop if budget is None else budget
            found = max(text.rfind(c, pos, limit) for c in _CUT_CHARS)
            end = pos
            if found >= pos:
                end = _last_clean_cut(text, pos, found + 1, _SCAN_OVERLAP_CHARS, _RULES)
            if end == pos:  # a run without a clean cut: it ends at the next one
                after = found + 1 if found >= pos else limit
                end = _first_clean_cut(text, after, hi, _SCAN_OVERLAP_CHARS, _RULES)
        # A long piece is only a run of non-whitespace (or the rest of a text with
        # none): it may hold no sequence at all, since each one costs memory.
        allowed = 0 if end - pos > _SCAN_RUN_CHARS else _SCAN_SEQUENCE_HARD
        if sequence_limit(text, pos, end, allowed) is None:
            yield pos, end, False
        else:  # the whitespace that ended it stays
            last = end
            while last > pos and text[last - 1].isspace():
                last -= 1
            yield pos, last, True
            if last < end:
                yield last, end, False
        pos = end


def _matches(text: str, rules: list[dict[str, Any]]) -> list[_Match]:
    """Everything :func:`_redact` replaces in *text*, as offsets of *text*."""
    out: list[_Match] = []
    for start, end, over in _pieces(text):
        if over:
            out.append((start, end, _SCAN_LIMIT_RULE, _limit_secret(start, end)))
        elif (start, end) == (0, len(text)):
            out.extend(_piece_matches(text, rules))
        else:
            out.extend(
                (s + start, e + start, rule, secret)
                for s, e, rule, secret in _piece_matches(text[start:end], rules)
            )
    return out


def _piece_matches(text: str, rules: list[dict[str, Any]]) -> list[_Match]:
    """:func:`_matches` for one piece of a text."""
    out = _sequence_matches(text, rules)
    # Disjoint and ascending, so only the last one starting before a match's end
    # can overlap it.
    starts = [match[0] for match in out]
    ends = [match[1] for match in out]
    for rule in rules:
        checkpoint()
        found: Iterable[re.Match[str]] = rule["pattern"].finditer(text)
        if rule.get("yields"):
            found = _left_by_others(rule["pattern"], found, out)
        for m in found:
            for at, secret in _secret_spans(rule, m):
                before = bisect.bisect_left(starts, at + len(secret))
                if not before or ends[before - 1] <= at:
                    out.append((at, at + len(secret), rule, secret))
    return out


def _left_by_others(
    pattern: re.Pattern[str], found: Iterable[re.Match[str]], others: list[_Match]
) -> Iterator[re.Match[str]]:
    """*found* without what *others* already cover, as :func:`_redact_piece` sees it.

    There the other rules have replaced their matches first, so a value ends where the
    first of them starts, and is none if too little is left.
    """
    spans = sorted((start, end) for start, end, _rule, _secret in others)
    starts = [start for start, _end in spans]
    reach = list(itertools.accumulate((end for _start, end in spans), max))
    for m in found:
        at, end = m.span(1)
        before = bisect.bisect_right(starts, at)
        if before and reach[before - 1] > at:
            # The start of the value is another's; what follows it is still part of it.
            taken = reach[before - 1]
            following = bisect.bisect_left(starts, taken)
            limit = min(end, starts[following]) if following < len(starts) else end
            rest = _VALUE_REST_RE.match(m.string, taken, limit) if taken < limit else None
            if rest is not None:
                yield rest
            continue
        if before < len(starts) and starts[before] < end:
            cut = pattern.match(m.string, m.start(), starts[before])
            if cut is None:
                continue
            m = cut
        yield m


def _redact_piece(
    text: str, rules: list[dict[str, Any]], strategy_for: Callable[[str], str]
) -> str:
    """:func:`_redact` for one piece of a text."""
    pieces: list[str] = []
    done = 0
    for start, end, rule, secret in _sequence_matches(text, rules):
        rule_id = str(rule["id"])
        pieces += (text[done:start], _replacement(rule_id, strategy_for(rule_id), secret))
        done = end
    if pieces:
        text = "".join(pieces) + text[done:]
    for rule in rules:
        checkpoint()
        text = _sub_rule(rule, text, strategy_for(str(rule["id"])))
    return text


def _redact(
    text: str, rules: list[dict[str, Any]], strategy_for: Callable[[str], str]
) -> str:
    """Replace every match of *rules* in *text*."""
    # Only what changed is kept, as its new text; the rest is cut from *text* again at
    # the end, one piece at a time: a text of N characters costs N more, not 2N.
    changed: list[tuple[int, int, str]] = []
    for start, end, over in _pieces(text):
        if over:
            marker = _replacement(
                _SCAN_LIMIT_ID, strategy_for(_SCAN_LIMIT_ID), _limit_secret(start, end)
            )
            changed.append((start, end, marker))
        elif (start, end) == (0, len(text)):
            return _redact_piece(text, rules, strategy_for)
        else:
            piece = text[start:end]
            new = _redact_piece(piece, rules, strategy_for)
            if new != piece:
                changed.append((start, end, new))
    if not changed:
        return text
    out = ""
    done = 0
    step = max(1, _SCAN_PIECE_CHARS)
    for start, end, new in [*changed, (len(text), len(text), "")]:
        for at in range(done, start, step):
            out += text[at : min(start, at + step)]
        out += new
        done = end
    return out


def _sub_rule(rule: dict[str, Any], text: str, strategy: str) -> str:
    """Replace every match of one rule in ``text``; context outside ``secret_group`` stays."""
    rule_id = str(rule["id"])

    def _repl(m: re.Match[str]) -> str:
        whole, base = m.group(), m.start()
        parts: list[str] = []
        done = 0
        for start, secret in _secret_spans(rule, m):
            parts += (whole[done : start - base], _replacement(rule_id, strategy, secret))
            done = start - base + len(secret)
        return "".join(parts) + whole[done:]

    text = str(rule["pattern"].sub(_repl, text))
    if rule.get("yields") and "[REDACTED:" in text:
        text = _MARKED_REST_RE.sub(_repl, text)
    return text


def _redact_named(
    name: str, value: str, strategy_for: Callable[[str], str],
    without: frozenset[str] = frozenset(),
) -> str:
    """Mask a secret in *value* that only *name* -- outside the string -- anchors.

    A structure is redacted one string at a time, so a rule that needs its key name
    never sees it in ``{"SecretAccessKey": value}`` or ``[flag, value]``.

    A rule that ``yields`` hides the whole value here, but leaves its marker to a rule that
    knows the value: that one names it in the stored line, and a digest over the structure
    has to agree with that line. Another rule that goes by a place, such as a URL's, stands
    after the rules that know a shape: there too the earlier one names the value.
    """
    offset = len(name) + 1
    for index, rule in enumerate(_RULES):
        if "secret_group" not in rule or rule["id"] in without:
            continue
        # Rebuilt per rule: an earlier rule's replacement changes the length of
        # *value*, and stale offsets would splice the next mask off target.
        joined = f"{name} {value}"
        found = _matches(joined, [rule])
        if rule.get("yields") and _after_a_taken_name(rule, joined, found):
            # A key among those values is left to its own rule, which also reads one that a
            # control sequence splits.
            known = _matches(joined, _known_rules(without))
            found += _after_a_taken_name(rule, joined, found + known)
        earlier: list[_Match] | None = None
        # Last match first, and joined once: a copy of *value* for each match is quadratic.
        pieces: list[str] = []
        kept_from = len(value)
        for start, end, matched, secret in sorted(found, key=lambda m: m[0], reverse=True):
            if start >= offset:
                replaced_by = str(matched["id"])  # the rule's, or the scan limit's
                marker = _replacement(replaced_by, strategy_for(replaced_by), secret)
                if matched.get("yields"):
                    marker = _known_marker(secret, strategy_for, _known_rules(without)) or marker
                elif matched is rule and _NAMED_BY_PLACE_BEFORE not in without:
                    if earlier is None:
                        before = [r for r in _RULES[:index] if r["id"] not in without]
                        earlier = sorted(_matches(joined, before), key=lambda m: m[0])
                    known_here = _rules_inside(earlier, start, end)
                    marker = _known_marker(secret, strategy_for, known_here) or marker
                pieces += (value[end - offset : kept_from], marker)
                kept_from = start - offset
        if pieces:
            pieces.append(value[:kept_from])
            value = "".join(reversed(pieces))
        if rule.get("yields") and "[REDACTED:" in value:
            value = _mask_marked_values(rule, joined[:offset] + value, strategy_for)[offset:]
    return value


#: A value after a name in a stored line, where another rule masked a part of it.
_MARKED_VALUE_RE = re.compile(
    rf"(?:{_NAMED_HEAD}|{_ARROW_NAMED_HEAD})"
    rf"((?={_UNIT}|\[REDACTED:)(?:{_NAMED_CHAR}|\[REDACTED:[A-Za-z0-9:\-]+\])*+"
    rf"(?:{_WIDE_CHAR}(?:(?!{_ANOTHER_NAME}){_NAMED_CHAR}|\[REDACTED:[A-Za-z0-9:\-]+\])*+)*+)"
)


def _mask_marked_values(
    rule: dict[str, Any], text: str, strategy_for: Callable[[str], str]
) -> str:
    """Hide what is left of such a value, as :func:`_redact_named` hid it in the original."""

    def _repl(m: re.Match[str]) -> str:
        whole = m.group(1)
        if "[" not in whole or _is_masked(whole):
            return m.group()
        rule_id = str(rule["id"])
        return m.group()[: -len(whole)] + _replacement(rule_id, strategy_for(rule_id), whole)

    return _MARKED_VALUE_RE.sub(_repl, text)


def _is_masked(value: str) -> bool:
    """Whether no letter or digit of *value* is left beside its markers."""
    return not any(c.isalnum() for c in _WHOLE_MARKER_RE.sub("", value))


def _known_rules(without: frozenset[str]) -> list[dict[str, Any]]:
    """The rules that know a value by its shape or place, not by a name alone."""
    return [r for r in _RULES if not r.get("yields") and r["id"] not in without]


#: A pack without this rule named a known key in a URL by its place in a structure, and took
#: the digests of arguments over that name. For a comparison with such a capsule it is kept.
_NAMED_BY_PLACE_BEFORE = "encoded-url-credential"


def _rules_inside(found: list[_Match], start: int, end: int) -> list[dict[str, Any]]:
    """The rules, in pack order, of the matches in *found* (by start) within the span.

    Not every rule that matches a value alone: a key known by its shape only is not read
    directly after a percent escape, so the stored line does not name it.
    """
    at = bisect.bisect_left(found, start, key=lambda m: m[0])
    ids = set()
    while at < len(found) and found[at][0] < end:
        if found[at][1] <= end:
            ids.add(found[at][2]["id"])
        at += 1
    return [rule for rule in _RULES if rule["id"] in ids]


def _known_marker(
    secret: str, strategy_for: Callable[[str], str], rules: list[dict[str, Any]]
) -> str | None:
    """*secret* as *rules* mask it; None if a letter or digit is left."""
    masked = _redact(secret, rules, strategy_for)
    return masked if _is_masked(masked) else None


#: Not a pack rule: it reads an argument vector, where the flag before a value says what
#: the value is. In free text the same words are usually help output or prose.
_FLAG_RULE: dict[str, Any] = {"id": "secret-flag-value", "severity": "high"}
_SECRET_FLAG_RE = re.compile(
    r"--?[A-Za-z0-9_.\-]*?(?:password|passwd|passphrase|secret|token|secret[_-]?key"
    r"|(?:api|access)[_-]?key)",
    re.IGNORECASE,
)
#: Names that end like a secret's and are not one: counts and tokenizer markers, such as
#: ``--eos-token``, ``--forced_bos_token`` and ``--image-start-token``. Every word of the
#: name has to be known: in ``--front-end-token`` or ``--launch-pad-token`` the marker's
#: word means something else, and a missed secret is worse than a masked option.
_MARKER_WORD = r"(?:max|min|num|eos|bos|pad|unk|sep|cls|mask|stop|start|end)"
#: What model libraries write around such a word. No word that can say whose a secret is
#: (``user``, ``chat``, ``session``, ``model``, ``tool``).
_BESIDE_A_MARKER = (
    r"(?:add|added|use|skip|drop|with|without|forced|force|override|custom|default"
    r"|decoder|encoder|tokenizer|text|label|image|img|vision|video|audio|codec|speech"
    r"|semantic|coarse|fim|think|thinking|reasoning|of|turn|utterance|slice|patch|grid"
    r"|entity|per|experts)"
)
_PLAIN_FLAG_RE = re.compile(
    rf"--?(?:{_BESIDE_A_MARKER}[_.\-])*{_MARKER_WORD}"
    rf"(?:[_.\-](?:{_BESIDE_A_MARKER}|{_MARKER_WORD}))*[_.\-]?token",
    re.IGNORECASE,
)
#: ``--show-token``, ``--ask-password``, ``--no-password``: switches, so the next argument is not
#: their value. Only names that are clearly switches: a missed secret is worse
#: than a masked file name.
_SWITCH_FLAG_RE = re.compile(r"--?(?:show|print|ask|prompt|no)[_.\-].*", re.IGNORECASE)
_NEXT_FLAG_RE = re.compile(r"--.*|-[A-Za-z]?", re.DOTALL)
#: ``sh -c``, ``bash -lc``: the next argument is a command line of its own.
_SHELL_C_RE = re.compile(r"-[A-Za-z]{0,4}c")
#: A flag and the gap before its value, inside a shell command line. The flag may carry
#: quoting (``"--password"``, ``--pass"word"``), which the shell removes before the
#: program reads it.
_SHELL_FLAG_RE = re.compile(
    r"(?<![^\s;&|(`])"
    r"((?:[A-Za-z0-9_.\-]++|\$(?=[\"'])|\\?[\"']|\\(?=[A-Za-z0-9_.\-]))++)"
    r"(=|(?:[ \t]|\\\r?\n)++)"
)
_FLAG_QUOTING_RE = re.compile(r"\$(?=[\"'])|[\\\"']")
#: A line break or tab written out before a flag, as in ``printf 'x\n--token y'``.
_WRITTEN_BREAK_RE = re.compile(r"\\[nrt](?=-)")
_FLAG_QUOTE_MARK_RE = re.compile(r"\\?[\"']")
# One shell word: quoted, escaped, substituted and bare parts with nothing between them.
# An open quote or bracket takes the rest. Every repeat is possessive, so a long line
# cannot backtrack.
_SHELL_WORD_RE = re.compile(
    rf"(?:\"(?:{SUBSTITUTION}|{BRACED}|{BACKTICKS}|\\.|[^\"\\`$]++|\$)*+(?:\"|\\?\Z)"
    r"|'[^']*+(?:'|\Z)"
    r"|\\\"(?:\\[^\"]|[^\"\\])*+\\\""  # \"a b\", inside a double-quoted command
    r"|\\(?:.|\Z)"
    rf"|{SUBSTITUTION}|{BRACED}|{BACKTICKS}|\$"
    r"|[^\s;&|()<>\"'\\`$]++)++",
    re.DOTALL,
)
#: A word made of plain ``$VAR`` / ``${VAR}`` references only: the line holds no secret.
#: A default (``${VAR:-x}``) or a command substitution can spell one out, ``'$x'`` and
#: ``$'x'`` are literal text, and so is whatever follows a reference in the same word.
_SHELL_REFERENCE_RE = re.compile(rf"(?:\\?\"(?:{VARIABLE})++\\?\"|{VARIABLE})++")
#: What the shell removes from a word before the program sees it.
_SHELL_QUOTING_CHARS_RE = re.compile(r"\\?[\"']|\\\r?\n")
#: Where a quoted stretch may open: an escape or a comment hides a quote character.
_SHELL_OPENING_RE = re.compile(r"(?<![^\s;&|(])#[^\n]*+|\\.|[\"'`]", re.DOTALL)
_DOUBLE_QUOTED_BODY_RE = re.compile(r"(?:\\.|[^\"\\])*+", re.DOTALL)
_WHOLE_MARKER_RE = re.compile(r"\[REDACTED:[A-Za-z0-9:\-]+\]")
#: Manifest keys whose list of strings is an argument vector.
_ARGV_KEYS = frozenset({"command", "argv"})
#: The programs of the ``curl-user-password`` and ``mysql-password`` rules, as an argument
#: vector names them: alone, in a ``bin`` or ``sbin`` directory, or as a ``.exe`` file
#: (so that the data directory of ``find /var/lib/mysql`` is none).
_PROGRAM_DIR = r"(?:\A|(?:\A|[/\\])s?bin[/\\]|[/\\](?=[^/\\]+\.exe\Z))"
_PROGRAM_RE = re.compile(
    _PROGRAM_DIR + r"(?:(?P<curl>curl)|(?P<mysql>mysql(?:dump|admin|import|check|show|slap)?"
    r"|mariadb(?:-dump|-admin|-import|-check)?)|(?P<sshpass>sshpass))(?:\.exe)?\Z"
)
#: ``-u``, ``-sSu``, ``--user`` before its value, and the same with the value joined on.
#: Only curl's switches may stand before the ``u``: ``-HAuth…`` holds another option.
_CURL_USER_FLAG = r"(?:-[sSkvfLiINgqOJ46#]{0,8}?[uU]|--(?:proxy-)?user)"
_CURL_USER_FLAG_RE = re.compile(_CURL_USER_FLAG)
_CURL_JOINED_RE = re.compile(r"-[sSkvfLiINgqOJ46#]{0,8}?[uU]|--(?:proxy-)?user=")
_CURL_USER_NAME_RE = re.compile(r"[^\s:\-][^\s:]{0,127}+")
#: ``-b`` or ``--cookie`` before the cookies, and with them joined on.
_CURL_COOKIE_FLAG_RE = re.compile(rf"-{_CURL_SWITCHES}b|--cookie")
_CURL_COOKIE_JOINED_RE = re.compile(rf"-{_CURL_SWITCHES}b|--cookie=")
_COOKIE_ARG_RE = re.compile(
    rf"(?={_COOKIE_NAME}=)(?=(?:(?!{_COOKIE_TELLING}){_COOKIE_PASSED}){{0,64}}+{_COOKIE_TELLING})"
)
#: The options of ``sshpass`` that take the next word.
_SSHPASS_VALUE_FLAGS = frozenset({"-f", "-d", "-P", "-p"})
#: What follows ``-p`` and is no password: a port, and the options of ``find``.
_MYSQL_NO_PASSWORD_RE = re.compile(r"rint[f0]?|ath|erm|rune|\d{1,5}(?::\d{1,5})?")


def _command_password(program: str, previous: str, arg: str) -> tuple[str, str] | None:
    """``(what stays, password)`` of an argument that gives *program* its password.

    The text rules read one string holding the command; here each argument is its own.
    """
    if program == "curl":
        flag, cookies = "", arg
        if not _CURL_COOKIE_FLAG_RE.fullmatch(previous):
            joined = _CURL_COOKIE_JOINED_RE.match(arg)
            flag, cookies = (joined.group(), arg[joined.end():]) if joined else ("", "")
        if _COOKIE_ARG_RE.match(cookies):
            return flag, cookies
    if program == "sshpass":
        kept, password = ("", arg) if previous == "-p" else (arg[:2], arg[2:])
        if previous != "-p" and kept != "-p":
            return None
    elif program == "mysql":
        kept, password = arg[:2], arg[2:]
        if kept != "-p" or _MYSQL_NO_PASSWORD_RE.fullmatch(password):
            return None
    else:
        flag, value = "", arg
        if not _CURL_USER_FLAG_RE.fullmatch(previous):
            joined = _CURL_JOINED_RE.match(arg)
            if joined is None:
                return None
            flag, value = joined.group(), arg[joined.end():]
        user, colon, password = value.partition(":")
        # Digits alone are a ``uid:gid``.
        if not colon or not _CURL_USER_NAME_RE.fullmatch(user) or password.isdecimal():
            return None
        kept = f"{flag}{user}:"
    # Not a variable, a template or a marker.
    if len(password) < 3 or password[0] in "$<{[%*" or password[0].isspace():
        return None
    return kept, password


def _is_secret_flag(name: str) -> bool:
    return bool(_SECRET_FLAG_RE.fullmatch(name)) and not _PLAIN_FLAG_RE.fullmatch(name)


def _takes_the_next_word(name: str) -> bool:
    return _is_secret_flag(name) and not _SWITCH_FLAG_RE.fullmatch(name)


def _left_to_the_pack(flag: str, value: str) -> bool:
    """A value already masked, or one a pack rule masks whole and so names better."""
    if value.startswith("[REDACTED"):
        return True
    masked = _redact_named(flag, redact_secrets_in_text(value), lambda _id: "mask")
    return bool(_WHOLE_MARKER_RE.fullmatch(masked))


def _quoted_stretches(line: str) -> list[tuple[int, int]]:
    """``(opening quote, closing quote)`` of each quoted or backtick stretch of a line."""
    out: list[tuple[int, int]] = []
    pos = 0
    while (m := _SHELL_OPENING_RE.search(line, pos)) is not None:
        pos = m.end()
        if m.group() in ("'", "`"):
            close = line.find(m.group(), pos)
        elif m.group() == '"':
            body = _DOUBLE_QUOTED_BODY_RE.match(line, pos)
            close = body.end() if body else pos
        else:
            continue
        close = len(line) if close < 0 else close
        out.append((m.start(), close))
        pos = close + 1
    return out


def _open_quote(flag: str) -> str:
    """The quote *flag* opens and does not close, as in ``"--password=a b"``."""
    marks = _FLAG_QUOTE_MARK_RE.findall(flag)
    return str(marks[0]) if marks and marks.count(marks[0]) % 2 else ""


class _Secret(NamedTuple):
    """A secret in a shell command line. ``line[start:end]`` is replaced by the marker,
    between ``before`` and ``after``."""

    start: int
    end: int
    value: str
    before: str = ""
    after: str = ""
    #: What to look for in an error text, if the value is from JSON.
    leaves: tuple[str, ...] = ()


def _secret_shell_flags(line: str) -> Iterator[_Secret]:
    """:func:`_mask_flag_values` inside one command line, a whole shell word at a time."""
    quoted = _quoted_stretches(line)
    done = 0
    for m in _SHELL_FLAG_RE.finditer(line):
        written, gap = m.groups()
        flag = _FLAG_QUOTING_RE.sub("", written)
        takes = _is_secret_flag if gap == "=" else _takes_the_next_word
        at_flag = m.start()
        if not takes(flag):
            # To the shell ``x\n--token`` is one word; whatever expands ``\n`` reads a flag.
            breaks = list(_WRITTEN_BREAK_RE.finditer(written))
            if breaks:
                at_flag += breaks[-1].end()
                written = written[breaks[-1].end():]
                flag = _FLAG_QUOTING_RE.sub("", written)
        if at_flag < done or not takes(flag):
            continue
        # ``"--flag=value"`` is one word that starts at the flag; its quote is kept.
        opened = _open_quote(written) if gap == "=" else ""
        start = at_flag if opened else m.end()
        # Inside a quoted command the word ends where that string does.
        at = bisect.bisect_right(quoted, (start - 1, len(line))) - 1
        stop = quoted[at][1] if at >= 0 and start <= quoted[at][1] else len(line)
        word = _SHELL_WORD_RE.match(line, start, stop) or _SHELL_WORD_RE.match(line, start)
        if word is None:
            continue
        value = line[m.end() : word.end()].removesuffix(opened)
        bare = _SHELL_QUOTING_CHARS_RE.sub("", value)
        if not bare or _SHELL_REFERENCE_RE.fullmatch(value):
            continue
        # A marker or a next flag that holds an expansion may still spell the secret out.
        if "$" not in bare and "`" not in bare and (
            _WHOLE_MARKER_RE.fullmatch(bare)
            or (gap != "=" and _NEXT_FLAG_RE.fullmatch(bare))
            or _left_to_the_pack(flag, value)
        ):
            continue
        yield _Secret(m.end(), word.end(), value, after=opened)
        done = word.end()


#: The tokens of a text that is known to be JSON. Possessive, so it cannot backtrack.
_JSON_TOKEN_RE = re.compile(
    r"\"(?:[^\"\\]|\\.)*+\"|[{}\[\]:,]|[^\s{}\[\]:,\"]++", re.DOTALL
)
#: What may stand before a JSON value: white space, a byte order mark, or what a page or
#: a chat leaves in a copied text (no-break and zero-width spaces).
_JSON_LEAD = " \t\r\n\v\f\ufeff\u00a0\u200b"
#: ``"name":``, ``'name':``, ``\"name\":``, ``{name:`` and the same with ``=>``, in a text
#: that is almost JSON. Not ``{name=``: that is a shell group.
_ALMOST_JSON_KEY_RE = re.compile(
    r"""(?:["'](?P<quoted>[\w.\-]++)\\*+["']|[{,]\s*+(?P<bare>[\w.\-]++))\s*+(?::|=>)"""
)
_CHARACTER_ESCAPE_RE = re.compile(r"\\(?:u00|x)([0-9A-Fa-f]{2})")


def _json_part(arg: str) -> tuple[str, str]:
    """``("", arg)``, or ``("--name=", value)``: the second part is what may be JSON."""
    name, separator, inline = arg.partition("=")
    return (name + separator, inline) if separator and arg.startswith("-") else ("", arg)


def _looks_like_json(text: str) -> bool:
    return text.lstrip(_JSON_LEAD).startswith(("{", "["))


def _loads_lenient(text: str, **options: Any) -> Any:
    """The JSON *text*, which may hold a raw line break in a string, as a pasted key has."""
    value = json.loads(text.lstrip(_JSON_LEAD), strict=False, **options)
    check_nesting(value)
    return value


def _names_a_secret(text: str) -> bool:
    """Whether *text*, which is almost JSON, seems to have a key with a secret's name."""
    text = _CHARACTER_ESCAPE_RE.sub(lambda m: chr(int(m[1], 16)), text)
    return any(
        _is_secret_flag("--" + (m["quoted"] or m["bare"]))
        for m in _ALMOST_JSON_KEY_RE.finditer(text)
    )


def _secret_json_values(text: str) -> list[tuple[int, int]] | None:
    """Where the values of secret keys are in *text*, which looks like JSON.

    A key is secret if a flag of that name is. ``None``: all of *text* is to be masked. It
    is too large or too deep to be checked, or no JSON reader takes it but it seems to name
    a secret: a trailing comma, a Python dictionary, two documents.
    """
    if len(text) > _SCAN_PIECE_CHARS:
        return None
    try:
        _loads_lenient(text)
    except json.JSONDecodeError:
        return None if _names_a_secret(text) else []
    except (ValueError, RecursionError):  # a number of too many digits, or too deep
        return None
    out: list[tuple[int, int]] = []
    level = 0
    start = -1  # of a secret key's value, once its first token is seen
    pending = False
    previous = ""
    for token in _JSON_TOKEN_RE.finditer(text):
        mark = token.group()
        if pending:
            pending, start = False, token.start()
        elif start < 0:
            pending = mark == ":" and _is_secret_flag(
                "--" + json.loads(previous, strict=False))
            previous = mark
            continue
        level += (mark in ("{", "[")) - (mark in ("}", "]"))
        if level == 0:
            out.append((start, token.end()))
            start = -1
    return out


def _mask_json_values(arg: str, replace: Callable[[str], str]) -> str:
    """*arg* with the values of secret keys masked, if it is a JSON object or list.

    Whatever is not masked stays as it was typed, which writing the parsed document back
    would not give: a repeated key would be lost.
    """
    if not _looks_like_json(arg):
        return arg
    values = _secret_json_values(arg)
    if values is None:
        return replace(arg)
    pieces: list[str] = []
    done = 0
    for start, end in values:
        raw = arg[start:end]
        if (value := _json_value_to_mask(raw)) is not None:
            pieces += (arg[done:start], json.dumps(replace(value)))
            done = end
    return "".join(pieces) + arg[done:]


def _json_value_to_mask(raw: str, *, for_the_pack: bool = True) -> str | None:
    """The JSON value *raw* of a secret key, to be masked whole. ``None`` if it is empty,
    which holds no secret, or masked already, or (*for_the_pack*) one the pack masks whole
    and names, as in :func:`_left_to_the_pack`.
    """
    value = json.loads(raw, strict=False)
    if value is None or isinstance(value, bool) or value in ("", [], {}):
        return None
    if _WHOLE_MARKER_RE.fullmatch(
        (redact_secrets_in_text(raw) if for_the_pack else raw).strip('"')
    ):
        return None
    return value if isinstance(value, str) else raw


#: How many command lines inside a command line are read: ``ssh h "sh -c '...'"``,
#: ``$(...)``. A word that goes deeper is masked whole if it seems to name a secret.
_MAX_SHELL_LEVELS = 4
#: A comment, or the first character of a word.
_SHELL_WORD_START_RE = re.compile(r"(?P<comment>#++[^\n]*+)|[^\s;&|()<>]")
#: What may stand before JSON in one word: ``--name=``, or ``NAME=`` as a shell sets it.
_SHELL_JSON_HEAD_RE = re.compile(r"(?:-[^=]*+|[A-Za-z_][\w.\-]*+)=")


class _JsonSecret(NamedTuple):
    """A secret in a text with its quoting undone."""

    start: int
    end: int
    #: The value, and what else to look for in an error text.
    values: tuple[str, ...]
    #: ``start`` and ``end`` are inside a string, whose quotes stay.
    inside: bool = False
    #: Where a quote is written that fits around the marker, for a value without its own.
    quote: tuple[int, int] = (0, 0)


def _json_secrets_in_shell(
    line: str, start: int, stop: int, variables: set[int], level: int
) -> list[_JsonSecret]:
    """The secrets in the words of ``line[start:stop]`` that are JSON.

    *variables* are the characters of *line* that stand for a plain ``$VAR``. They hold no
    secret, so a value of nothing else is kept.
    """
    out: list[_JsonSecret] = []
    pos = start
    while (m := _SHELL_WORD_START_RE.search(line, pos, stop)) is not None:
        if m["comment"]:
            pos = m.end()
            if level < _MAX_SHELL_LEVELS and ("{" in m[0] or "[" in m[0]):
                body = m.end() - len(m[0].lstrip("#"))
                out += _json_secrets_in_shell(line, body, pos, variables, level + 1)
            continue
        word = read_shell_word(line, m.start(), stop)
        pos = word.end
        typed = line[word.start : word.end]
        if "{" not in typed and "[" not in typed:
            continue
        if variables:
            word.variables.update(i for i, at in enumerate(word.starts) if at in variables)
        out += _as_written(line, word, _json_secrets_in_word(line, word, level))
        for first, last in word.expansions:
            inner = line[first:last]
            if inner.startswith("${") or level == _MAX_SHELL_LEVELS:
                if _names_a_secret(inner):
                    out.append(_JsonSecret(first, last, (inner,)))
            else:
                first += 2 if inner.startswith("$") else 1
                last -= inner.endswith("`") and last > first
                out += _json_secrets_in_shell(line, first, last, variables, level + 1)
    return out


def _json_secrets_in_word(line: str, word: ShellWord, level: int) -> list[_JsonSecret]:
    """The secrets in ``word.plain``: JSON, or a command line with JSON in it."""
    plain = word.plain
    head = m.end() if (m := _SHELL_JSON_HEAD_RE.match(plain)) else 0
    body = plain[head:]
    lead = len(body) - len(body.lstrip(_JSON_LEAD))
    # ``{ echo a; }`` and ``{"a": 1}`` with no quotes around it are several words.
    if _looks_like_json(body) and (
        body.endswith(("}", "]"))
        or _SHELL_QUOTING_CHARS_RE.search(line, word.start, word.starts[head + lead])
        or line[word.starts[head + lead]] == "\\"
    ):
        if word.exact:
            values = _secret_json_values(body)
        else:
            values = None if _names_a_secret(body) else []
        if values is None:
            return [_JsonSecret(head, len(plain), (body,))]
        out = []
        for start, end in values:
            start, end = start + head, end + head
            raw = plain[start:end]
            inside = raw.startswith('"')
            first, last = start + inside, end - inside
            if first < last and word.variables.issuperset(range(first, last)):
                continue
            # The pack sees the line as it is written.
            as_typed = level == 1 and raw[inside : len(raw) - inside] == (
                line[word.starts[start] : word.ends[end - 1]].strip('\\"'))
            value = _json_value_to_mask(raw, for_the_pack=as_typed)
            if value is not None:
                key = plain.rfind('"', 0, start)
                out.append(_JsonSecret(
                    first, last, (value,), inside, (0, 0) if inside else (key, key + 1)))
        return out
    if plain == line[word.start : word.end] or not ("{" in plain or "[" in plain):
        return []
    if level == _MAX_SHELL_LEVELS:
        return [_JsonSecret(0, len(plain), (plain,))] if _names_a_secret(plain) else []
    return _json_secrets_in_shell(plain, 0, len(plain), word.variables, level + 1)


def _as_written(line: str, word: ShellWord, secrets: list[_JsonSecret]) -> list[_JsonSecret]:
    """*secrets* of ``word.plain``, where they are written in *line*.

    The word is masked whole if the marker would not fit in its quoting: a value that
    starts in one quoting and ends in another, or a quote that is never closed.
    """
    if not secrets:
        return []
    out = []
    for start, end, values, inside, (quote, after) in secrets:
        first = word.ends[start - 1] if inside else word.starts[start]
        last = word.starts[end] if inside else word.ends[end - 1]
        if inside or line[first:last] != values[0]:
            values = (*values, line[first:last])
        out.append(_JsonSecret(
            first, last, values, inside,
            (word.starts[quote], word.ends[after - 1]) if after else (0, 0)))
    marked = _with_a_mark(line, word.start, word.end, out)
    again = read_shell_word(marked, 0, len(marked))
    if (
        word.exact and again.exact and again.end == len(marked)
        and again.plain == _with_a_mark(word.plain, 0, len(word.plain), secrets)
    ):
        return out
    values = tuple(value for secret in secrets for value in secret.values)
    return [_JsonSecret(word.start, word.end, (word.plain, *values))]


def _with_a_mark(text: str, start: int, stop: int, secrets: list[_JsonSecret]) -> str:
    pieces: list[str] = []
    for secret in _outermost(secrets):
        quote = text[slice(*secret.quote)]
        pieces += (text[start : secret.start], quote, "x", quote)
        start = secret.end
    return "".join(pieces) + text[start:stop]


def _outermost[T: (_Secret, _JsonSecret)](secrets: Iterable[T]) -> Iterator[T]:
    """*secrets* in their order in the text, without one that is inside another."""
    last = -1
    for secret in sorted(secrets, key=lambda s: (s.start, -s.end)):
        if secret.end > last:
            last = secret.end
            yield secret


def _mask_shell_line(line: str, replace: Callable[[str], str], leaves: list[str]) -> str:
    """*line* with the secret flag values and the secret values in JSON words masked.

    What to look for in an error text, for a value from JSON, is added to *leaves*.
    """
    secrets = list(_secret_shell_flags(line))
    if "{" in line or "[" in line:
        for found in _json_secrets_in_shell(line, 0, len(line), set(), 1):
            quote = line[slice(*found.quote)]
            secrets.append(_Secret(
                found.start, found.end, found.values[0], quote, quote, found.values))
    pieces: list[str] = []
    done = 0
    for secret in _outermost(secrets):
        for value in secret.leaves:
            leaves.append(value)
            if _looks_like_json(value):
                leaves += _json_leaves(value, whole=True)
        if secret.start < done:  # it begins in the one before: one marker for both
            done = secret.end
            continue
        pieces += (
            line[done : secret.start], secret.before, replace(secret.value), secret.after)
        done = secret.end
    return "".join(pieces) + line[done:]


def _mask_flag_values(
    argv: Sequence[str], strategy: str
) -> tuple[list[str], list[tuple[str, str]], list[str]]:
    """``(masked argv, [(secret, replacement)], leaves)`` for :func:`mask_secret_flag_values`.

    The *leaves* are the secrets from JSON inside a shell command line, in each form that
    :func:`mask_flag_values_in_text` looks for.
    """
    found: list[tuple[str, str]] = []
    leaves: list[str] = []

    def replace(value: str) -> str:
        marker = _replacement(str(_FLAG_RULE["id"]), strategy, value)
        found.append((value, marker))
        return marker

    out: list[str] = []
    previous = ""
    program = ""
    for arg in argv:
        name, separator, inline = arg.partition("=")
        head, body = _json_part(arg)
        if (
            _takes_the_next_word(previous)
            and arg
            and not _NEXT_FLAG_RE.fullmatch(arg)
            and not _left_to_the_pack(previous, arg)
        ):
            out.append(replace(arg))
        elif separator and inline and _is_secret_flag(name):
            keep = _left_to_the_pack(name, inline)
            out.append(arg if keep else f"{name}={replace(inline)}")
        elif (
            program
            and (given := _command_password(program, previous, arg))
            # Cookies are replaced here: the copies masked one argument at a time do not see
            # the flag that names them.
            and (_COOKIE_ARG_RE.match(given[1]) or not _left_to_the_pack(previous, given[1]))
        ):
            out.append(given[0] + replace(given[1]))
        elif (masked := _mask_json_values(body, replace)) != body:
            out.append(head + masked)
        elif _SHELL_C_RE.fullmatch(previous):
            out.append(_mask_shell_line(arg, replace, leaves))
        else:
            out.append(arg)
        # The command that `sshpass` runs has a `-p` of its own.
        if (
            program == "sshpass"
            and not arg.startswith("-")
            and previous not in _SSHPASS_VALUE_FLAGS
        ):
            program = ""
        previous = arg
        if named := _PROGRAM_RE.search(arg):
            program = named.lastgroup or ""
    return out, found, leaves


def mask_secret_flag_values(argv: Sequence[str]) -> list[str]:
    """*argv* with the value of every ``--password``/``--token``/``--api-key`` style
    flag masked, for a copy that is recorded -- never for the command that is run.
    So is the value of a key of such a name in a JSON object or list that is an argument
    or the value of any ``--name=``, also as a word of an ``sh -c`` command line. And so is
    a password given to ``curl -u``, ``mysql -p`` or ``sshpass -p``, and the cookies given to
    ``curl -b``, after the program in *argv*.

    A value the pack masks whole is left as it is, for the pack to mask and name.
    """
    return _mask_flag_values(argv, "mask")[0]


def mask_flag_values_in_text(text: str, argv: Sequence[str], values: Sequence[str] = ()) -> str:
    """*text* with every secret-flag value of *argv*, and each of *values*, masked.

    For text that may quote the command, such as a submit client's error: without
    the flag beside it nothing says a value is a password. A value is matched as
    is, in each of its :func:`_spellings` and with Kubernetes' ``$$``; each string and number
    inside a secret JSON object counts as one. What would garble the text everywhere is
    masked only where it reads as a value: see :class:`_Remembered`. With more than
    :data:`_MAX_REMEMBERED` values the text is not searched but masked whole.
    """
    masked, found, leaves = _mask_flag_values(argv, "mask")
    marker = _replacement(str(_FLAG_RULE["id"]), "mask", "")
    given = [value for value, _ in found]
    # A value from a shell line still has its quotes.
    given += [_SHELL_QUOTING_CHARS_RE.sub("", value) for value in given]
    wholes: dict[str, str] = {}
    # A JSON argument also as a whole: nothing is beside a short value in it. The quotes
    # may start after ``--name=``, and a message may have trimmed the text.
    for arg, kept in zip(argv, masked, strict=True):
        head, body = _json_part(arg)
        safe = kept[len(head) :] if kept.startswith(head) else kept
        if arg == kept or not _looks_like_json(body):
            continue
        leaves += _json_leaves(body, whole=safe == marker)
        for whole, shown in ((arg, kept), (body, safe), (body.strip(), safe.strip())):
            for double in ("$", "$$"):
                wholes.update(zip(
                    _spellings(whole.replace("$", double)),
                    _spellings(shown.replace("$", double)), strict=True))
    if len({*given, *leaves}) > _MAX_REMEMBERED:
        return marker
    remembered = _Remembered(given, leaves, values, marker)
    return remembered.mask(text, wholes)


#: A value shorter than this, or one of the words, is masked only where it reads as a
#: value: replaced everywhere, ``1`` or ``true`` would garble the whole text.
_MIN_EVERYWHERE = 4
_ORDINARY_WORDS = frozenset({"true", "false", "null", "none"})
#: Shorter than this, a value of only digits or only letters is not masked inside a longer
#: number or word: ``123456`` is not in ``job 1234567``.
_MIN_INSIDE_A_WORD = 8
#: How many values are looked for in one text. The work grows with this times the text.
_MAX_REMEMBERED = 1000
#: An escape sequence just before a value is not a part of the word: ``\\nabcdef``.
_ESCAPE_END_RE = re.compile(
    r"(?:\\[A-Za-z]|\\x[0-9A-Fa-f]{2}|\\u[0-9A-Fa-f]{4}|%[0-9A-Fa-f]{2}|\[[0-9;]*[A-Za-z])\Z"
)
#: A marker this module writes. Not any ``[REDACTED:...]``: that could hold a value.
_OWN_MARKER_RE = re.compile(
    r"\[REDACTED:(?:%s)\]" % "|".join(
        re.escape(str(rule["id"])) for rule in (*_RULES, _SCAN_LIMIT_RULE, _FLAG_RULE))
)
#: A string, or a word outside of one, in a text that is almost JSON; and the colon that
#: makes it a key. An open string takes the rest, so nothing is read twice.
_ALMOST_JSON_LEAF_RE = re.compile(
    r"""(?:"(?P<double>(?:[^"\\]|\\.?)*+)"?|'(?P<single>(?:[^'\\]|\\.?)*+)'?"""
    r"""|(?P<bare>[^\s"'{}\[\],:]++))(?P<key>\s*+(?::|=>))?""",
    re.DOTALL,
)


def _json_leaves(body: str, *, whole: bool) -> list[str]:
    """The strings and numbers in *body* that are secret: under a secret key, or, for a
    body that is masked *whole*, all but its keys.
    """
    try:
        # Numbers as they are typed.
        document = _loads_lenient(body, parse_int=str, parse_float=str)
    except (ValueError, RecursionError):
        out = []
        for text in {body, body.replace('\\"', '"')}:
            for m in _ALMOST_JSON_LEAF_RE.finditer(text):
                if m["key"] is None and (leaf := m["double"] or m["single"] or m["bare"]):
                    out.append(leaf)
                    if "\\" in leaf:
                        out.append(re.sub(r"\\(.)", r"\1", leaf, flags=re.DOTALL))
        return out
    out = []
    pending = [(document, whole)]
    while pending:
        value, secret = pending.pop()
        if isinstance(value, dict):
            pending += [(v, secret or _is_secret_flag("--" + k)) for k, v in value.items()]
        elif isinstance(value, list):
            pending += [(v, secret) for v in value]
        elif secret and value and isinstance(value, str):
            out.append(value)
    return out


def _escaped_for_html(text: str) -> str:
    """The JSON string *text* as Go writes it, and so ``kubectl``: safe inside HTML."""
    return text.replace("&", r"\u0026").replace("<", r"\u003c").replace(">", r"\u003e")


def _spellings(text: str) -> list[str]:
    """*text*, and the ways a client may print it: quoted for a shell, in YAML or Python,
    as JSON, and as JSON inside JSON (a manifest in an annotation). The same ways in the
    same order for every text.
    """
    escaped = [json.dumps(text)[1:-1], json.dumps(text, ensure_ascii=False)[1:-1]]
    escaped += [_escaped_for_html(form) for form in escaped]
    # Go and ``jq`` keep a character that is not ASCII as it is, in the inner JSON too.
    inner = [
        json.dumps(form, ensure_ascii=ascii_only)[1:-1]
        for ascii_only in (True, False) for form in escaped
    ]
    escaped += [*inner, *map(_escaped_for_html, inner)]
    escaped += [
        re.sub(r"\\u[0-9a-f]{4}", lambda m: r"\u" + m[0][2:].upper(), form) for form in escaped
    ]
    return [text, shlex.quote(text), text.replace("'", "''"), repr(text)[1:-1], *escaped]


class _Remembered:
    """The secret values of one command, to find in a text.

    A long value is masked wherever it occurs. One that is short or an ordinary word is
    masked after a secret name (``--token 1``, ``"token": "1"``); if it is a *leaf* of a
    JSON argument, also where it is a whole JSON string or number. All values are found in
    the text as it was, so nothing is masked inside a marker, and what overlaps is masked
    together.
    """

    def __init__(
        self, given: Sequence[str], leaves: Sequence[str], values: Sequence[str], marker: str
    ) -> None:
        self._marker = marker
        self._everywhere: set[str] = set()
        named: set[str] = set()
        quoted: set[str] = set()
        for group, short in ((given, (named,)), (leaves, (named, quoted)), (values, ())):
            for value in filter(None, group):
                ordinary = len(value) < _MIN_EVERYWHERE or value.lower() in _ORDINARY_WORDS
                for forms in short if short and ordinary else (self._everywhere,):
                    for plain in (value, value.replace("$", "$$")):
                        forms.update(_spellings(plain))
        self._named = named and re.compile(
            r"(?<![\w-])(?P<name>--?[A-Za-z][\w-]*|[A-Za-z][\w-]*(?=\\*[\"']?\s*[:=]))"
            r"(?:[=:,\[\s]|\\*[\"']|\\n|-\s)+" + self._any(named) + r"(?![A-Za-z0-9_])"
        )
        self._quoted = quoted and re.compile(
            r"(?:[\"']|[:\[,]\s*+)" + self._any(quoted) + r"(?=\\*[\"']|\s*[,}\]])"
        )

    @staticmethod
    def _any(forms: set[str]) -> str:
        return "(?P<value>%s)" % "|".join(map(re.escape, sorted(forms, key=len, reverse=True)))

    def mask(self, text: str, wholes: Mapping[str, str]) -> str:
        """*text* masked. *wholes* are the JSON arguments, each with what is shown for it."""
        spans: list[tuple[int, int, str]] = []
        for form, shown in wholes.items():
            if form in text:
                clean = self.mask(shown, {})
                spans += [(*span, clean) for span in _occurrences(text, form)]
        for form in self._everywhere:
            spans += [
                (*span, self._marker) for span in _occurrences(text, form)
                if _stands_alone(text, *span)
            ]
        if self._named:
            spans += [
                (*m.span("value"), self._marker) for m in self._named.finditer(text)
                if _is_secret_flag("--" + m["name"].lstrip("-"))
            ]
        if self._quoted:
            spans += [(*m.span("value"), self._marker) for m in self._quoted.finditer(text)]
        return _replace_spans(text, spans)


def _occurrences(text: str, form: str) -> Iterator[tuple[int, int]]:
    at = text.find(form)
    while at >= 0:
        yield at, at + len(form)
        at = text.find(form, at + len(form))


def _stands_alone(text: str, start: int, end: int) -> bool:
    """False for a short number inside a longer number, or a short word inside a longer one."""
    form = text[start:end]
    if len(form) >= _MIN_INSIDE_A_WORD or not (form.isdigit() or form.isalpha()):
        return True
    alike = str.isdigit if form.isdigit() else str.isalpha
    before = text[max(0, start - 16) : start]
    return not (
        alike(text[end : end + 1])
        or (alike(before[-1:]) and not _ESCAPE_END_RE.search(before))
    )


def _replace_spans(text: str, spans: list[tuple[int, int, str]]) -> str:
    """*text* with each span replaced; spans that overlap are replaced by the first, the
    longest at its start. A span inside a marker is left out.
    """
    markers = [m.span() for m in _OWN_MARKER_RE.finditer(text)]
    pieces: list[str] = []
    done = 0
    last = -1  # where the span before this one ended
    for start, end, shown in sorted(spans, key=lambda span: (span[0], -span[1])):
        at = bisect.bisect_right(markers, (start, len(text))) - 1
        if at >= 0 and end <= markers[at][1]:
            continue
        if start < last:
            last = done = max(last, end)
            continue
        pieces += (text[done:start], shown)
        last = done = end
    return "".join(pieces) + text[done:]


def redact_record_line(line: str) -> str:
    """One serialized capsule record with every rule match masked, as finalisation does.

    For a writer whose capsule nothing scans afterwards (the standalone proxies).
    """
    originals: dict[str, str] = {}
    redacted = redact_structured_text("record.jsonl", _shield_line(line, originals))
    return _unshield(redacted, originals)


def redact_structured_text(name: str, text: str) -> str:
    """:func:`redact_secrets_in_text` for the text of the YAML or JSON file *name*.

    Where it takes only quotes, a masked value stays a string and the file still parses
    (:func:`keep_structure`); otherwise the text redaction stands.
    """
    return keep_structure(name, text, redact_secrets_in_text(text))


def redact_secrets_in_text(text: str, strategy: str = "mask") -> str:
    """Mask every rule match in ``text`` — same pack the capsule scanner uses.

    Reused by the lifecycle-event emitter (ADR-0137 D5) as the
    scan-before-emit payload-hygiene pass. Applies the ``mask`` strategy unless
    another is named; returns the redacted text.
    """
    return _redact(text, _RULES, lambda _id: strategy)


def cut_after_redaction(text: str, limit: int) -> str:
    """At most *limit* characters of *text*, for a record the scan reads later.

    A cut can take the end off a secret, such as the ``@host`` of a URL password, so
    that no rule matches what is left. A text that has to be cut is therefore redacted
    first; the redaction proof then has no finding for it. A shorter one is returned
    unchanged, for the finalize scan to redact and record.
    """
    return text if len(text) <= limit else redact_secrets_in_text(text)[:limit]


def redact_json_strings(value: Any, *, pack: str | None = None) -> Any:
    """A copy of a JSON-like value with every rule match masked in every string.

    Same rule pack and ``mask`` placeholder (``[REDACTED:<rule>]``) as the capsule
    scanner. ADR-0306 digests ``record.tool`` arguments and results over this
    redacted form, so a detected secret contributes only its placeholder and a
    stored digest is never an offline guessing oracle for it (the NF-166 lesson).

    *pack* leaves out the rules newer than that pack version, to compare a value with one
    that was recorded under it. Only for a comparison in memory: what it returns can hold a
    secret that the current rules mask, and so can say more in a digest.
    """
    return _redact_strings(value, without=rules_newer_than(pack))[0]


def redact_identifiers(value: Any) -> Any:
    """:func:`redact_json_strings` for names and ids: distinctive-prefix rules only.

    The bare-hex and bare-alphanumeric rules would mask ordinary dataset ids (an
    MD5 or SHA-1 used as a sample id).
    """
    return _redact_strings(value, anchored_only=True)[0]


def scan_text_rule_ids(text: str) -> list[str]:
    """Rule ids from the ADR-0009 pack that match *text*, in pack order.

    The text-level counterpart of :func:`redact_secrets_in_text`, which transforms but does
    not report. :class:`SecretScannerV0` is file-oriented — it walks ``_SCAN_TARGETS`` inside
    a capsule directory — so a caller holding a bare string had no way to ask *which* rule
    fired. NF-166 needs exactly that: on a match it suppresses the typed-text digest
    entirely, and the reason has to name the rule.

    One rule set, one reader: this iterates the same ``_RULES`` the scanner and the redactor
    use, so a new rule reaches all three at once.
    """
    found: set[str] = set()
    limit = False
    for start, end, over in _pieces(text):
        if over:
            limit = True
            continue
        piece = text if (start, end) == (0, len(text)) else text[start:end]
        seen = views(piece)
        for rule in _RULES:
            if str(rule["id"]) not in found and (
                rule["pattern"].search(piece)
                or any(next(_view_spans(rule, view), None) is not None for view in seen)
            ) and not (
                rule.get("yields")
                and all(match[2] is not rule for match in _piece_matches(piece, _RULES))
            ):
                found.add(str(rule["id"]))
    ids = [str(rule["id"]) for rule in _RULES if str(rule["id"]) in found]
    return [*ids, _SCAN_LIMIT_ID] if limit else ids


def rule_severity(rule_id: str) -> str:
    """The severity of a rule id that :func:`scan_text_rule_ids` returned."""
    for rule in (*_RULES, _SCAN_LIMIT_RULE):
        if str(rule["id"]) == rule_id:
            return str(rule["severity"])
    raise KeyError(rule_id)


def recompute_chain_hash(proof: dict[str, Any]) -> dict[str, Any]:
    """Recompute chain_hash over a proof's canonical JSON. Returns the same dict."""
    proof = dict(proof)
    proof.pop("chain_hash", None)
    canonical = json.dumps(proof, sort_keys=True, separators=(",", ":"))
    proof["chain_hash"] = _sha256(canonical.encode())
    return proof


def _is_binary(data: bytes) -> bool:
    if b"\x00" in data:
        return True
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


# A file that is not clean UTF-8 is read as a binary: only the key rules, and a match drops
# it. A program that prints one Latin-1 word, or one NUL, makes its whole output such a file,
# and a password beside its name would be kept. But to change bytes in a file that only looks
# like text destroys it (a length, an offset or a checksum no longer fits), and no share of
# bad bytes tells the two apart. So such a file is masked only where all of these show text:
# it is named as a log or a text document, it starts with no binary signature, and it holds
# neither two NUL bytes in a row nor a control byte that text does not hold.
_TEXT_SUFFIXES = (
    # `.txt` takes the captured stdout and stderr.
    ".txt", ".log", ".env", ".json", ".jsonl", ".yaml", ".yml", ".ini", ".cfg", ".conf",
    ".toml", ".csv", ".md",
)
_BINARY_SIGNATURES = (
    # Images, audio and video.
    b"\x89PNG", b"\xff\xd8\xff", b"GIF8", b"II*\x00", b"MM\x00*", b"RIFF", b"OggS", b"fLaC",
    b"ID3", b"P4\n", b"P5\n", b"P6\n",
    # Archives and compressed streams.
    b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08", b"\x1f\x8b", b"BZh", b"\xfd7zXZ",
    b"\x28\xb5\x2f\xfd", b"\x04\x22\x4d\x18", b"7z\xbc\xaf", b"Rar!", b"!<arch>",
    # Programs.
    b"\x7fELF", b"\xfe\xed\xfa", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe",
    b"\x00asm",
    # Data: databases, tables, arrays, models, pickles (protocols 2 to 5), Java streams, PDF.
    b"SQLite format 3\x00", b"PAR1", b"ORC", b"ARROW1", b"\x89HDF", b"\x93NUMPY", b"GGUF",
    b"Obj\x01", b"\x80\x02", b"\x80\x03", b"\x80\x04", b"\x80\x05", b"\xac\xed", b"%PDF-",
)
#: Control bytes that text does not hold. Not NUL (`env -0` separates lines by it), tab, a
#: line or page break, BEL, backspace or ESC.
_CONTROL_BYTES = bytes([*range(1, 7), *range(0x0E, 0x1B), *range(0x1C, 0x20), 0x7F])
#: The words a name rule starts from, where a value can follow: not `max_tokens`. One
#: pattern each, so that each search is for a literal. Looked for in lower-cased bytes.
_NAME_WORD_RES = tuple(
    re.compile(word + rb"""(?=[\\"'\]\s:=_\-\x07\x08\x1b\x91-\x94])""")
    for word in (
        rb"pass(?:word|wd|phrase)", rb"secret(?:[_\-]?key)?", rb"token",
        rb"api[_ \-]?key", rb"access[_ \-]?key", rb"account[_]?key", rb"signing_key",
        rb"_(?:pass|pwd)", rb"auth(?:token)?",
    )
)
#: Terminal codes and line continuations, which can stand inside a name.
_SPLITTING_BYTES_RE = re.compile(rb"\x1b\[[0-?]{0,64}[ -/]{0,8}[@-~]|[\x07\x08\x1b]|\\\r?\n[ \t]*")
#: Bytes that are not UTF-8 and no Latin-1 letter, as ``surrogateescape`` reads them: no
#: value goes over one. 0xC0-0xFF are letters there, and can be part of a value.
_STRAY_BYTES_RE = re.compile(r"([\udc80-\udcbf]+)")
#: No shorter piece of text holds a name and a value.
_SHORTEST_NAMED = 12
#: cp1252's curly quotes, as ``surrogateescape`` reads them: quotes to a name rule. The text
#: is read once as it is and once with these, so nothing is masked that was not before.
_CP1252_QUOTES = str.maketrans({0xDC91: "'", 0xDC92: "'", 0xDC93: '"', 0xDC94: '"'})
_CP1252_QUOTE_RE = re.compile("[\udc91-\udc94]")
_ASCII_QUOTE_RE = re.compile(r"""["']""")
_WRITTEN_QUOTE_RE = re.compile("[\"'\udc91-\udc94]")


#: Every match of a name rule reads one of these words, which a test checks: a new name
#: rule or alternative that reads another word needs it added here.
_NAME_ANCHOR_RE = re.compile(r"(?i:pas|sec|tok|api|acc|pwd|sig|aut)")


def _names_nothing(piece: str) -> bool:
    """True when no name rule can match or rewrite anything in *piece*.

    A log full of bad bytes is read as one short piece per stretch between them, and
    searching each with every rule takes most of the time such a log costs. A long
    piece, one with control sequences, which can split a word, and one that already
    holds a marker are searched all the same.
    """
    return (
        len(piece) <= _GAP_MAX
        and _NAME_ANCHOR_RE.search(piece) is None
        and "[REDACTED:" not in piece
        and not has_sequence(piece)
    )


def _readings(text: str) -> tuple[str, ...]:
    """*text*, and *text* with cp1252's quotes read as quotes where it has any."""
    quoted = _quotes_read(text)
    return (text,) if quoted == text else (text, quoted)


def _quotes_read(text: str) -> str:
    """*text* with cp1252's quotes read as quotes. ``translate`` alone takes seconds over
    a large log, and most hold none."""
    return text.translate(_CP1252_QUOTES) if _CP1252_QUOTE_RE.search(text) else text


def _with_quotes_of(masked: str, original: str) -> str:
    """*masked* with each quote written as *original* wrote it: masking takes no quote."""
    written = _WRITTEN_QUOTE_RE.findall(original)
    if len(written) != len(_ASCII_QUOTE_RE.findall(masked)):
        return masked
    marks = iter(written)
    return _ASCII_QUOTE_RE.sub(lambda _m: next(marks), masked)


#: A byte-order mark that shows UTF-16 text, and the codec behind it.
_UTF16_BOMS = {codecs.BOM_UTF16_LE: "utf-16-le", codecs.BOM_UTF16_BE: "utf-16-be"}


def _utf16_text(data: bytes, ref: str) -> tuple[bytes, str, str, bytes] | None:
    """``(head, codec, text, tail)`` of a text file written as UTF-16, else None.

    With a byte-order mark, as PowerShell's ``>`` writes, or without one where the
    NUL bytes and printable characters show UTF-16 text. Read as bytes, no rule sees
    a value in it. ``head`` is what comes before the text: the mark, nothing, or the
    lines of a log that starts as plain text and has UTF-16 appended. ``tail`` is
    the odd byte of a text cut inside a character. Half a surrogate pair stays in
    ``text``, so a rewrite with ``surrogatepass`` keeps every byte.
    """
    if not ref.lower().endswith(_TEXT_SUFFIXES) or data.startswith(codecs.BOM_UTF32_LE):
        return None
    head = data[:2]
    codec = _UTF16_BOMS.get(head)
    if codec is None:
        from novafabric.pii.envelope import utf16_encoding  # noqa: PLC0415 - heavy

        # Plain lines before the line of the first NUL byte are read as plain text,
        # however much UTF-16 follows them.
        head = data[: data.rfind(b"\n", 0, max(0, data.find(b"\0"))) + 1]
        plain = head.strip() and len(head.translate(None, _CONTROL_BYTES)) == len(head)
        codec = utf16_encoding(data[len(head) :], "surrogatepass") if plain else None
        if codec is None:
            head, codec = b"", utf16_encoding(data, "surrogatepass")
        if codec is None:
            return None
    end = len(data) - (len(data) - len(head)) % 2
    try:
        text = data[len(head) : end].decode(codec, "surrogatepass")
    except UnicodeDecodeError:
        return None
    return head, codec, text, data[end:]


def _between_stray_bytes(text: str) -> Iterator[tuple[int, int]]:
    """The spans of *text* between its stray bytes, one at a time: a file full of them
    would otherwise be held as millions of small strings."""
    start = 0
    for stray in _STRAY_BYTES_RE.finditer(text):
        yield start, stray.start()
        start = stray.end()
    yield start, len(text)


def _holds_name_word(data: bytes) -> bool:
    lowered = data.lower()
    if any(word.search(lowered) for word in _NAME_WORD_RES):
        return True
    joined = _SPLITTING_BYTES_RE.sub(b"", lowered)
    return len(joined) != len(lowered) and any(word.search(joined) for word in _NAME_WORD_RES)


def _holds_named_text(fh: BinaryIO, ref: str) -> bool:
    """Whether *fh* is text in which a name rule may find a value to mask (see above).

    It stops at the first byte that shows a binary, so a large binary costs little.
    """
    if not ref.lower().endswith(_TEXT_SUFFIXES):
        return False
    named = False
    tail = b""
    for chunk in iter(lambda: fh.read(1 << 20), b""):
        checkpoint()
        if not tail and (chunk.startswith(_BINARY_SIGNATURES) or chunk[257:262] == b"ustar"):
            return False
        window = tail + chunk
        if b"\0\0" in window or len(chunk.translate(None, _CONTROL_BYTES)) != len(chunk):
            return False
        named = named or _holds_name_word(window)
        tail = window[-256:]
    return named


#: Window and overlap for streaming an artifact over MAX_ARTIFACT_SCAN_BYTES.
#: The overlap bounds the longest match that is always seen whole.
_STREAM_WINDOW_BYTES = 8 * 1024 * 1024
_STREAM_OVERLAP_BYTES = 64 * 1024
_WHITESPACE_RE = re.compile(r"\s")
#: How many windows of whitespace-free text are carried before cutting inside it.
_STREAM_MAX_CARRY_WINDOWS = 4


def _looks_binary(head: bytes) -> bool:
    """:func:`_is_binary` for the first window of a stream (a cut UTF-8 sequence is fine)."""
    if b"\x00" in head:
        return True
    try:
        codecs.getincrementaldecoder("utf-8")().decode(head, final=False)
    except UnicodeDecodeError:
        return True
    return False


def _byte_windows(fh: BinaryIO, digest: Any) -> Iterator[tuple[int, bytes, bool]]:
    """``(offset, window, final)`` over *fh*: windows overlapping by the stream overlap."""
    carry = b""
    base = 0
    step = max(1, _STREAM_WINDOW_BYTES - _STREAM_OVERLAP_BYTES)
    while True:
        raw = fh.read(step if carry else _STREAM_WINDOW_BYTES)
        if digest is not None:
            digest.update(raw)
        window = carry + raw
        final = not raw or len(raw) < (step if carry else _STREAM_WINDOW_BYTES)
        if window:
            yield base, window, final
        if final:
            return
        keep = min(len(window), _STREAM_OVERLAP_BYTES)
        base += len(window) - keep
        carry = window[len(window) - keep:]


#: What a rule may read after its match: the closing quote and the bracket behind a field's
#: value, or the END line behind a key. A cut in there would lose the match.
_MATCH_TAIL_RE = re.compile(
    r"""(?:\\*+["'])?+(?:\s|\\++[rnt]){0,64}+(?:[,}\]]|-----END )?+"""
)


#: A part that began right behind one of these would lose what says that the ``token`` there
#: marks a place in a list (:data:`_PAGING_WORDS`), and mask it.
_PAGING_BEHIND_RE = re.compile("(?:" + "|".join(_PAGING_WORDS) + r")[ _-]\Z")
_PAGING_BEHIND_CHARS = max(len(word) for word in _PAGING_WORDS) + 1


def _match_spans(
    text: str, start: int, stop: int, rules: list[dict[str, Any]]
) -> Iterator[tuple[int, int]]:
    """The span of every match of *rules* in ``text[start:stop]``, as offsets of *text*.

    A compiled pattern given *start* still sees the text before it for look-behinds
    and word boundaries. A rule's ``body`` is read where it has one, the pattern
    without its boundaries: a value with another key right behind it is matched only
    once that key is replaced, and a cut must not have separated it from its name.
    """
    for rule in rules:
        checkpoint()
        for m in rule.get("body", rule["pattern"]).finditer(text, start, stop):
            yield m.span()
    part = text[start:stop]
    # The same without control sequences. The whole match counts, not just
    # the secret: an anchoring key name must stay with its value.
    for view in views(part):
        for rule in rules:
            checkpoint()
            for m in rule.get("body", rule["pattern"]).finditer(view.text):
                first, last = view.span(*m.span())
                yield start + first, start + last
    # A name with a gap too long to match is refused, not matched: it counts too.
    try:
        for m in _long_gaps(part):
            yield start + m.start(), start + m.end()
    except RecursionError:  # as in :func:`_pieces`, which then refuses the whole text
        return


def _protected_spans(
    text: str, lo: int, hi: int, overlap: int, rules: list[dict[str, Any]],
    between_strays: bool = False,
) -> list[tuple[int, int]]:
    """The stretches that a cut in ``(lo, hi]`` must not fall inside, merged and ascending.

    A match of at most *overlap* characters that crosses such a cut lies whole within
    one overlap of the range, so only that much is read. With *between_strays* the
    text is matched as :meth:`SecretScannerV0._mask_named_in_text` matches it.
    """
    start, stop = max(0, lo - overlap), min(len(text), hi + overlap)
    if not between_strays:
        found = list(_match_spans(text, start, stop, rules))
    else:
        found = []
        for reading in _readings(text[start:stop]):
            for first, last in _between_stray_bytes(reading):
                if last - first >= _SHORTEST_NAMED:
                    piece = reading[first:last]
                    found += (
                        (start + first + a, start + first + b)
                        for a, b in _match_spans(piece, 0, len(piece), rules)
                    )
    merged: list[tuple[int, int]] = []
    for first, last in sorted(found):
        tail = _MATCH_TAIL_RE.match(text, last)
        last = tail.end() if tail else last
        # Matches that only touch leave a place to cut between them.
        if merged and first < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], last))
        else:
            merged.append((first, last))
    return merged


def _clean_cuts(
    text: str, lo: int, hi: int, overlap: int, rules: list[dict[str, Any]],
    between_strays: bool, *, backwards: bool,
) -> Iterator[int]:
    """The positions in ``(lo, hi]`` that follow whitespace and split no match.

    Cuts follow whitespace because rules anchor on word boundaries and look-behinds:
    a cut inside a run of word characters would give the next part a different
    context than the whole text has.
    """
    after_space = [m.end() for m in _WHITESPACE_RE.finditer(text, lo, hi)]
    if not after_space:
        return
    spans = _protected_spans(text, lo, hi, overlap, rules, between_strays)
    starts = [start for start, _end in spans]
    for position in reversed(after_space) if backwards else after_space:
        before = bisect.bisect_left(starts, position)
        if (not before or spans[before - 1][1] <= position) and not _PAGING_BEHIND_RE.search(
            text, max(0, position - _PAGING_BEHIND_CHARS), position
        ):
            yield position


#: How many overlaps are read at once when the first one held no clean cut. Each read
#: takes one overlap more on both sides, so longer ones cost less per character.
_CUT_SEARCH_GROWTH = 8


def _last_clean_cut(
    text: str, floor: int, upto: int, overlap: int, rules: list[dict[str, Any]],
    between_strays: bool = False,
) -> int:
    """The last clean cut in ``(floor, upto]``, or *floor* if there is none."""
    hi, step = upto, max(1, overlap)
    while hi > floor:
        lo = max(floor, hi - step)
        cuts = _clean_cuts(text, lo, hi, overlap, rules, between_strays, backwards=True)
        cut = next(cuts, None)
        if cut is not None:
            return cut
        hi, step = lo, max(1, overlap) * _CUT_SEARCH_GROWTH
    return floor


def _first_clean_cut(
    text: str, after: int, stop: int, overlap: int, rules: list[dict[str, Any]]
) -> int:
    """The first clean cut in ``(after, stop]``, or *stop* if there is none."""
    lo, step = after, max(1, overlap)
    while lo < stop:
        hi = min(stop, lo + step)
        cut = next(_clean_cuts(text, lo, hi, overlap, rules, False, backwards=False), None)
        if cut is not None:
            return cut
        lo, step = hi, max(1, overlap) * _CUT_SEARCH_GROWTH
    return stop


def _forced_cut(
    text: str, safe: int, overlap: int, limit: int, rules: list[dict[str, Any]],
    between_strays: bool,
) -> int:
    """Where to cut a text of *limit* characters or more that has no clean cut.

    *safe*, or an edge of the match around it: its start, or, where that would carry
    too much, its end if the match was read to one. Documented residual: a match
    longer than the overlap, or matches that run into one another over the whole
    text, can be split.
    """
    for start, end in _protected_spans(text, safe, safe, overlap, rules, between_strays):
        if start < safe < end:
            if start and len(text) - start < limit:
                return start
            return end if end < len(text) else safe
    return safe


def _text_segments(fh: BinaryIO, digest: Any, errors: str = "replace") -> Iterator[str]:
    """Decoded text of *fh* as consecutive segments that tile it exactly.

    Each segment ends at least :data:`_STREAM_OVERLAP_BYTES` before the decoded
    window's end, after whitespace and inside no match (:func:`_last_clean_cut`),
    so a match up to the overlap's length is never split. What follows is carried
    into the next read, at most :data:`_STREAM_MAX_CARRY_WINDOWS` windows of it.
    *digest*, if given, is updated with the raw bytes. ``surrogateescape`` is read
    for :meth:`SecretScannerV0._mask_named_in_text`, so by its rules.
    """
    decoder = codecs.getincrementaldecoder("utf-8")(errors=errors)
    named_only = errors == "surrogateescape"
    rules = _NAME_RULES if named_only else _RULES
    carry = ""
    searched = 0  # up to here the carried text has no clean cut: more text adds none
    while True:
        raw = fh.read(_STREAM_WINDOW_BYTES)
        if digest is not None:
            digest.update(raw)
        final = not raw
        text = carry + decoder.decode(raw, final=final)
        if final:
            if text:
                yield text
            return
        safe = max(0, len(text) - _STREAM_OVERLAP_BYTES)
        cut = _last_clean_cut(
            text, searched, safe, _STREAM_OVERLAP_BYTES, rules, named_only
        )
        if cut == searched:
            cut = 0
        limit = _STREAM_MAX_CARRY_WINDOWS * _STREAM_WINDOW_BYTES
        if len(text) - cut >= limit:
            cut = _forced_cut(text, safe, _STREAM_OVERLAP_BYTES, limit, rules, named_only)
        if cut:
            yield text[:cut]
        carry = text[cut:]
        searched = max(0, safe - cut)


def _stream_hash(fh: BinaryIO) -> str:
    h = hashlib.sha256()
    for chunk in iter(lambda: fh.read(1 << 20), b""):
        checkpoint()
        h.update(chunk)
    return "sha256:" + h.hexdigest()


#: The scanner's ``operation`` name in a ``_capsule_fs`` refusal.
_SCAN_OPERATION = "the secret scanner"


def merge_scan_results(
    proof: dict[str, Any],
    targets: list[dict[str, Any]],
    findings: list[dict[str, Any]],
    bytes_redacted: int = 0,
) -> dict[str, Any]:
    """Fold later scan results into an existing proof and re-chain it.

    A target whose ``ref`` is already in the proof is replaced (with its
    findings), so a file scanned twice is reported once, as finally written.
    """
    proof = dict(proof)
    new_refs = {t["ref"] for t in targets}
    kept_targets = [t for t in proof.get("targets", []) if t["ref"] not in new_refs]
    kept_findings = [f for f in proof.get("findings", []) if f["target_ref"] not in new_refs]
    all_findings = kept_findings + list(findings)
    proof["targets"] = kept_targets + list(targets)
    proof["findings"] = all_findings
    proof["findings_count"] = {
        "total": len(all_findings), "by_severity": _count_by_severity(all_findings)
    }
    proof["bytes_scanned"] = sum(int(t["bytes_scanned"]) for t in proof["targets"])
    proof["bytes_redacted"] = int(proof.get("bytes_redacted", 0)) + max(0, bytes_redacted)
    return recompute_chain_hash(proof)


#: Rules that know a key only by its length and alphabet. A signature or a digest is random
#: text that they match, so a thinking block's and a DSSE envelope's signature and a
#: CycloneDX hash are exempt.
_SHAPE_ONLY_IDS = frozenset(str(r["id"]) for r in _RULES if r.get("shape_only"))


def signature_filler(signature: str) -> str | None:
    """What the rules are to read in place of *signature*, when only shape-only rules
    match it: a filler of the same length that no rule matches. None when they must read
    the signature itself.
    """
    found = set(scan_text_rule_ids(signature))
    if not found or not found <= _SHAPE_ONLY_IDS:
        return None
    # Random, so it stands for this signature only.
    return f"~{os.urandom(8).hex()}~".ljust(len(signature), "~")


#: A filler as :func:`signature_filler` makes it, up to the quote that ends the string.
_FILLER_RE = re.compile(r"~[0-9a-f]{16}~++")


def _unshield(text: str, originals: Mapping[str, str]) -> str:
    """*text* with each filler in *originals* put back to its signature, in one pass."""
    if not originals:
        return text
    return _FILLER_RE.sub(lambda m: originals.get(m[0], m[0]), text)


def exempt_signature(block: Any) -> Any:
    """*block* as the rules are to read it: a ``thinking`` block whose ``signature``
    only shape-only rules match gets a filler of the same length in its place. A
    signature that any other rule matches is left to be read in full.
    """
    if not isinstance(block, dict) or block.get("type") != "thinking":
        return block
    signature = block.get("signature")
    if not isinstance(signature, str):
        return block
    mark = signature_filler(signature)
    return block if mark is None else {**block, "signature": mark}


def _shield_line(line: str, originals: dict[str, str]) -> str:
    """One model-call record with the exempt signatures of its thinking blocks taken
    out, each noted in *originals* under its filler. Only the block positions of a
    record are read -- request message content and kept reply blocks -- and only a
    line written as the capsule writer writes it; any other is returned as it is.
    """
    checkpoint()
    if '"thinking"' not in line:
        return line
    try:
        record = json.loads(line)
        if json.dumps(record, separators=(",", ":")) != line:
            return line
    except (ValueError, RecursionError):
        return line
    if not isinstance(record, dict):
        return line

    def shield(holder: Any, key: Any) -> None:
        block = holder[key]
        shielded = exempt_signature(block)
        if shielded is not block:
            originals[shielded["signature"]] = block["signature"]
            holder[key] = shielded

    messages = record.get("gen_ai.request.messages")
    for message in messages if isinstance(messages, list) else []:
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list):
            for index in range(len(content)):
                shield(content, index)
    extensions = record.get("extensions")
    kept = extensions.get("io.novafabric.content_blocks") if isinstance(extensions, dict) else None
    for entry in kept if isinstance(kept, list) else []:
        if isinstance(entry, dict) and "block" in entry:
            shield(entry, "block")
    return json.dumps(record, separators=(",", ":"))


class SecretScannerV0:
    def __init__(
        self,
        capsule_dir: Path,
        run_id: str,
        strategy_overrides: dict[str, str] | None = None,
        *,
        all_streams: bool = False,
        staged: StagedRedaction | None = None,
        as_written: Mapping[str, bytes] | None = None,
    ) -> None:
        """*all_streams*: the main pass also scans every other file the capsule keeps
        (:func:`iter_other_targets`). Capture passes it, so ``capsule.yaml``, written after
        that pass, is never on disk beside a raw stream, and a masker reads each file after
        the built-in rules. ``nova redact`` does not: a finished capsule may hold signed
        files added after capture.

        *staged*: rewrites and removals are held there instead of made, so a scan that
        stops has changed nothing. *as_written*: ``ref -> bytes`` to scan in place of a
        stream's own, for one the caller rewrites before it commits *staged*.
        """
        self._staged = staged
        self._unread: set[Path] = set()
        self._as_written = dict(as_written or {})
        self._dir = capsule_dir
        self._run_id = run_id
        self._all_streams = all_streams
        self._overrides: dict[str, str] = {}
        for rule_id, strategy in (strategy_overrides or {}).items():
            if strategy not in _VALID_STRATEGIES:
                raise ValueError(
                    f"invalid strategy {strategy!r} for rule {rule_id!r}; "
                    f"expected one of {sorted(_VALID_STRATEGIES)}"
                )
            self._overrides[rule_id] = strategy
        #: ``(ref, sha256)`` of each text this scanner read in full and found clean.
        self._clean: set[tuple[str, str]] = set()

    def _strategy_for(self, rule_id: str) -> str:
        return self._overrides.get(rule_id, "mask")

    # -- finding construction -------------------------------------------------

    def _finding(
        self,
        rule: dict[str, Any],
        kind: str,
        ref: str,
        offset: int,
        matched: str,
        strategy: str,
        length: int | None = None,
    ) -> dict[str, Any]:
        rule_id = str(rule["id"])
        return {
            "finding_id": new_ulid(),
            "rule_id": rule_id,
            "rule_version": "0.1.0",
            "pack": PACK_NAME,
            "severity": rule["severity"],
            "target_kind": kind,
            "target_ref": ref,
            "byte_offset": offset,
            # The span replaced in the file: *matched* and any sequence inside it.
            "byte_length": (
                len(matched.encode(errors="surrogatepass")) if length is None else length
            ),
            "match_hash": "sha256:" + _match_digest(rule_id, matched),
            "redaction_strategy": strategy,
            "replacement": _replacement(rule_id, strategy, matched),
        }

    def _span_findings(
        self,
        content: str,
        rules: list[dict[str, Any]],
        kind: str,
        ref: str,
        base: int = 0,
        strategy: str | None = None,
    ) -> list[dict[str, Any]]:
        return self._match_findings(
            content, _matches(content, rules), kind, ref, base, strategy
        )

    def _match_findings(
        self,
        content: str,
        matches: Iterable[_Match],
        kind: str,
        ref: str,
        base: int,
        strategy: str | None,
    ) -> list[dict[str, Any]]:
        findings: list[dict[str, Any]] = []
        for start, end, rule, secret in matches:
            checkpoint()
            findings.append(self._finding(
                rule, kind, ref, base + start, secret,
                strategy or self._strategy_for(str(rule["id"])),
                _utf8_length(content, start, end),
            ))
        return findings

    def _text_findings(self, content: str, kind: str, ref: str) -> list[dict[str, Any]]:
        # Offsets are on the original content, before any substitution.
        return self._span_findings(content, _RULES, kind, ref)

    def _redact_text(self, content: str) -> str:
        return _redact(content, _RULES, self._strategy_for)

    @staticmethod
    def _target(
        kind: str,
        ref: str,
        *,
        bytes_scanned: int,
        findings: list[dict[str, Any]],
        hash_before: str,
        hash_after: str,
        binary: bool = False,
        skip_reason: str | None = None,
    ) -> dict[str, Any]:
        if _holds_chosen_value(findings):
            hash_before = _withheld_digest(hash_before)
        target: dict[str, Any] = {
            "kind": kind,
            "ref": ref,
            "bytes_scanned": bytes_scanned,
            "findings_count": len(findings),
            "skipped": skip_reason is not None,
            "binary": binary,
            "hash_before_redaction": hash_before,
            "hash_after_redaction": hash_after,
        }
        if skip_reason is not None:
            target["skip_reason"] = skip_reason
        return target

    # -- target enumeration ---------------------------------------------------

    def _artifact_targets(self) -> Iterator[tuple[Path, str, str]]:
        return iter_artifact_targets(self._dir, self._unread.add)

    def _unread_folders(self) -> list[tuple[str, str]]:
        """``(ref, kind)`` of each folder the walk could not read; the ref is safe to say."""
        dirs = dict(ARTIFACT_SCAN_DIRS)
        refs = sorted(path.relative_to(self._dir).as_posix() for path in self._unread)
        return [
            (
                _redact(ref, _DROP_RULES, lambda _id: "mask"),
                dirs.get(ref.split("/", 1)[0], OTHER_FILE_KIND),
            )
            for ref in refs
        ]

    def _skipped_folders(self, listed: set[str]) -> list[dict[str, Any]]:
        """A skipped target for each unread folder whose ref is not in *listed*."""
        skipped = []
        for ref, kind in self._unread_folders():
            if ref in listed:
                continue
            reason = f"the folder {ref} cannot be read, so its files were not read"
            logger.warning("novafabric.secrets: %s", reason)
            skipped.append(
                self._target(
                    kind, ref, bytes_scanned=0, findings=[],
                    hash_before=_EMPTY_HASH, hash_after=_EMPTY_HASH,
                    skip_reason=reason[:500],
                )
            )
        return skipped

    def _refuse_unread(self) -> None:
        """A redaction (its writes are staged) must not succeed past what it did not read.

        The scan at the end of a capture goes on and records the folder as skipped.
        """
        if self._staged is not None and (unread := self._unread_folders()):
            raise UnreadableFolderError(unread[0][0])

    def _all_capsule_files(self) -> Iterator[tuple[Path, str, str, bool]]:
        """``(path, ref, kind, structured)`` for every file the residual pass rescans.

        Every regular file in the capsule except :data:`_RESIDUAL_EXCLUDED` (top
        level) and anything under ``.seal/``; symlinks are neither followed nor
        yielded. ``structured`` marks the streams the main pass scans as text
        (``_scan_structured``) rather than as artifacts that may be binary.
        """
        structured = dict(_SCAN_TARGETS)
        fixed = dict(ARTIFACT_SCAN_TARGETS)
        dirs = dict(ARTIFACT_SCAN_DIRS)
        for path in _regular_files(self._dir, self._unread.add):
            ref = path.relative_to(self._dir).as_posix()
            if ref in _RESIDUAL_EXCLUDED:
                continue
            if ref in structured:
                yield path, ref, structured[ref], True
            elif ref in fixed:
                yield path, ref, fixed[ref], False
            else:
                top = ref.split("/", 1)[0]
                kind = dirs.get(top, OTHER_FILE_KIND) if "/" in ref else OTHER_FILE_KIND
                yield path, ref, kind, False

    # -- file names -----------------------------------------------------------

    def _name_findings(self, ref: str, kind: str) -> tuple[str, list[dict[str, Any]]]:
        """Findings for a key-shaped secret in a file's *path*, and the redacted ref.

        A path is not file content, but it is written into the capsule twice: as a
        ``ref`` in this proof and as a key of the manifest's ``evidence_digests``.
        Only :data:`_DROP_RULES` apply -- a content-addressed name such as
        ``outputs/media/<64-hex>`` must never trip the bare-hex rule. Offsets are
        into the path string.
        """
        findings = self._span_findings(ref, _DROP_RULES, kind, ref, strategy="drop")
        safe_ref = _redact(ref, _DROP_RULES, lambda _id: "mask")
        for f in findings:
            f["target_ref"] = safe_ref
        return safe_ref, findings

    def _drop_named(
        self,
        path: Path,
        fh: BinaryIO,
        safe_ref: str,
        kind: str,
        findings: list[dict[str, Any]],
    ) -> tuple[dict[str, Any], list[dict[str, Any]], int]:
        size = os.fstat(fh.fileno()).st_size
        digest = _stream_hash(fh)
        self._remove(path)
        logger.warning(
            "novafabric.secrets: artifact %s has a secret in its file name and was "
            "dropped from the capsule",
            safe_ref,
        )
        return (
            self._target(
                kind, safe_ref,
                bytes_scanned=0,
                findings=findings,
                hash_before=digest,
                hash_after=_EMPTY_HASH,
            ),
            findings,
            size,
        )

    # -- per-file scanning ----------------------------------------------------

    def _open(self, ref: str) -> BinaryIO:
        """Open capsule file *ref* for reading: no link followed, no FIFO opened.

        The capsule is untrusted input once the workload has run (it may be
        bind-mounted into a container), so a symlink planted at a stream is
        refused here rather than read -- and therefore never rewritten through.
        """
        return open_capsule_file(self._dir, ref, operation=_SCAN_OPERATION)

    def _replace(self, ref: str, data: bytes | Iterable[bytes], file_mode: int) -> None:
        if self._staged is None:
            with writable_folder(self._dir, ref):
                replace_capsule_file(
                    self._dir, ref, data, operation=_SCAN_OPERATION, file_mode=file_mode
                )
        else:
            self._staged.replace(ref, data, file_mode=file_mode)

    def _remove(self, path: Path) -> None:
        if self._staged is None:
            ref = path.relative_to(self._dir).as_posix()
            with writable_folder(self._dir, ref):
                remove_capsule_file(self._dir, ref, operation=_SCAN_OPERATION)
        else:
            self._staged.remove(path.relative_to(self._dir).as_posix())

    def _refused(
        self, ref: str, kind: str, exc: BaseException
    ) -> tuple[dict[str, Any], list[dict[str, Any]], int]:
        """A skipped target for a file that is not a regular file: never read or rewritten."""
        reason = f"stream_tampered: {ref} is not a regular file and was not read ({exc})"
        logger.warning("novafabric.secrets: %s", reason)
        return (
            self._target(
                kind, ref,
                bytes_scanned=0,
                findings=[],
                hash_before=_EMPTY_HASH,
                hash_after=_EMPTY_HASH,
                skip_reason=reason[:500],
            ),
            [],
            0,
        )

    def _unreadable(
        self, ref: str, kind: str
    ) -> tuple[dict[str, Any], list[dict[str, Any]], int]:
        """A skipped target for a file that may not be opened.

        The scan goes on, so the maskers still run and withhold this one file rather
        than a failed finalisation withholding all of them. One that stays unreadable
        fails ``evidence_digests``: it is never sealed unread.
        """
        reason = f"the file {ref} cannot be read, so it was not read"
        logger.warning("novafabric.secrets: %s", reason)
        return (
            self._target(
                kind, ref, bytes_scanned=0, findings=[],
                hash_before=_EMPTY_HASH, hash_after=_EMPTY_HASH,
                skip_reason=reason[:500],
            ),
            [],
            0,
        )

    def _scan_structured(
        self, path: Path, ref: str, kind: str
    ) -> tuple[dict[str, Any], list[dict[str, Any]], int]:
        try:
            with self._open(ref) as fh:
                file_mode = stat.S_IMODE(os.fstat(fh.fileno()).st_mode)
                original = self._as_written[ref] if ref in self._as_written else fh.read()
        except (CapsuleEntryError, IsADirectoryError, NotADirectoryError) as exc:
            return self._refused(ref, kind, exc)
        return self._scan_text_bytes(ref, kind, original, file_mode)

    def _scan_text_bytes(
        self, ref: str, kind: str, original: bytes, file_mode: int
    ) -> tuple[dict[str, Any], list[dict[str, Any]], int]:
        hash_before = _sha256(original)
        if (ref, hash_before) in self._clean:
            # The residual pass over bytes the main pass read: the same rules would
            # read the same text again and find nothing again. Any other byte is read.
            return (
                self._target(
                    kind, ref, bytes_scanned=len(original), findings=[],
                    hash_before=hash_before, hash_after=hash_before,
                ),
                [],
                0,
            )
        content = original.decode("utf-8", errors="replace")
        signatures: dict[str, str] = {}
        if ref == "model-calls.jsonl":
            content = "\n".join(_shield_line(x, signatures) for x in content.split("\n"))
        findings = self._text_findings(content, kind, ref)
        # No finding means no rule matched, so redacting would scan it all again
        # to replace nothing.
        if findings:
            masked = keep_structure(ref, content, self._redact_text(content))
            if ref == "energy-receipts.jsonl":  # its lines carry a hash of themselves
                from novafabric.energy._receipt import (  # noqa: PLC0415
                    rehash_redacted_receipts,
                )

                masked = rehash_redacted_receipts(content, masked)
            content = masked
        redacted = _unshield(content, signatures).encode("utf-8")
        removed = 0
        if redacted != original:
            # An atomic rename: whatever is at *ref* now (a link swapped in
            # after the read included) is replaced, never written through.
            self._replace(ref, redacted, file_mode)
            removed = max(0, len(original) - len(redacted))
        elif not findings:
            self._clean.add((ref, hash_before))
        return (
            self._target(
                kind, ref,
                bytes_scanned=len(original),
                findings=findings,
                hash_before=hash_before,
                hash_after=hash_before if redacted == original else _sha256(redacted),
            ),
            findings,
            removed,
        )

    def _scan_artifact(
        self, path: Path, ref: str, kind: str
    ) -> tuple[dict[str, Any], list[dict[str, Any]], int]:
        try:
            fh = self._open(ref)
        except (CapsuleEntryError, IsADirectoryError, NotADirectoryError) as exc:
            return self._refused(ref, kind, exc)
        except PermissionError:
            if self._staged is not None:
                raise  # a redaction must not succeed past what it did not read
            return self._unreadable(ref, kind)
        with fh:
            return self._scan_open_artifact(path, fh, ref, kind)

    def _scan_open_artifact(
        self, path: Path, fh: BinaryIO, ref: str, kind: str
    ) -> tuple[dict[str, Any], list[dict[str, Any]], int]:
        safe_ref, name_findings = self._name_findings(ref, kind)
        if name_findings:
            return self._drop_named(path, fh, safe_ref, kind, name_findings)
        st = os.fstat(fh.fileno())
        size = st.st_size
        if size > MAX_ARTIFACT_SCAN_BYTES:
            # Review capture-runners-02: this file was skipped — sealed unscanned,
            # so a key anywhere in a long agent's stdout stayed in the clear. It
            # is too big to hold in memory, so it is scanned in a stream.
            return self._scan_large_artifact(path, fh, ref, kind, size, stat.S_IMODE(st.st_mode))
        original = fh.read()
        if not _is_binary(original):
            return self._scan_text_bytes(ref, kind, original, stat.S_IMODE(st.st_mode))

        # Binary: scan extracted strings; a binary cannot be redacted in place,
        # so one that carries a secret is dropped from the capsule (ADR-0009).
        findings = self._binary_findings(original, len(original), kind, ref, 0)
        hash_before = _sha256(original)
        if not findings:
            wide = _utf16_text(original, ref)
            if wide is not None:
                masked_wide = self._mask_utf16(
                    ref, kind, original, wide, stat.S_IMODE(st.st_mode), hash_before
                )
                if masked_wide is not None:
                    return masked_wide
            data = io.BytesIO(original)
            if _holds_named_text(data, ref):
                masked = self._mask_named_in_text(
                    data, ref, kind, len(original), stat.S_IMODE(st.st_mode), hash_before
                )
                if masked is not None:
                    return masked
            return (
                self._target(
                    kind, ref,
                    bytes_scanned=len(original),
                    findings=[],
                    hash_before=hash_before,
                    hash_after=hash_before,
                    binary=True,
                ),
                [],
                0,
            )
        self._remove(path)
        logger.warning(
            "novafabric.secrets: binary artifact %s contains %d secret match(es) "
            "and was dropped from the capsule",
            ref, len(findings),
        )
        return (
            self._target(
                kind, ref,
                bytes_scanned=len(original),
                findings=findings,
                hash_before=hash_before,
                hash_after=_EMPTY_HASH,
                binary=True,
            ),
            findings,
            len(original),
        )

    def _mask_utf16(
        self, ref: str, kind: str, original: bytes, wide: tuple[bytes, str, str, bytes],
        file_mode: int, hash_before: str,
    ) -> tuple[dict[str, Any], list[dict[str, Any]], int] | None:
        """Mask UTF-16 text as any text, written back as it was; None when nothing matches."""
        head, codec, text, tail = wide
        plain = head.decode("utf-8", errors="surrogateescape")
        # Plain text appended afterwards has no NUL byte: it starts after the last one,
        # or after the low byte that follows it. Read as UTF-16 it is other characters,
        # so a value in it is looked for in the bytes. A text cut inside a character has
        # no such low byte (big-endian) or one byte more (little-endian), so both places
        # are tried; the usual one wins unless the other shows more.
        nul = max(original.rfind(b"\0"), len(head) - 1)
        start, appended = len(original), ""
        in_appended: list[dict[str, Any]] = []
        for at in (nul + 2, nul + 1) if codec == "utf-16-be" else (nul + 1, nul + 2):
            if at >= len(head):
                rest = original[at:].decode("utf-8", errors="surrogateescape")
                found = self._span_findings(rest, _RULES, kind, ref, 0)
                if len(found) > len(in_appended):
                    start, appended, in_appended = at, rest, found
        half = b""
        if in_appended:
            whole = start - (start - len(head)) % 2
            text = original[len(head) : whole].decode(codec, "surrogatepass")
            half, tail = original[whole:start], b""
        findings = self._span_findings(plain, _RULES, kind, ref, 0)
        findings += self._span_findings(text, _RULES, kind, ref, 0)
        if not findings and not in_appended:
            return None  # the caller reads the bytes
        findings += in_appended
        redacted = (
            self._redact_text(plain).encode("utf-8", errors="surrogateescape")
            + self._redact_text(text).encode(codec, errors="surrogatepass")
            + half
            + tail
            + self._redact_text(appended).encode("utf-8", errors="surrogateescape")
        )
        self._replace(ref, redacted, file_mode)
        return (
            self._target(
                kind, ref, bytes_scanned=len(original), findings=findings,
                hash_before=hash_before, hash_after=_sha256(redacted),
            ),
            findings,
            max(0, len(original) - len(redacted)),
        )

    def _scan_large_artifact(
        self, path: Path, fh: BinaryIO, ref: str, kind: str, size: int, file_mode: int
    ) -> tuple[dict[str, Any], list[dict[str, Any]], int]:
        """Scan an artifact over :data:`MAX_ARTIFACT_SCAN_BYTES` without loading it.

        Text is read in :data:`_STREAM_WINDOW_BYTES` windows that overlap by
        :data:`_STREAM_OVERLAP_BYTES` (:func:`_text_segments`), so every match up to
        the overlap's length lies whole in one segment. A first pass collects the
        findings; only if there are any is the file rewritten, by a second pass that
        streams the redacted segments into an atomic replace. A binary is
        string-scanned the same way and, as below the limit, dropped if it carries a
        secret. Residual: a single match longer than the overlap (64 KiB) can be
        split across two segments.
        """
        first = fh.read(_STREAM_WINDOW_BYTES)
        fh.seek(0)
        if _looks_binary(first):
            dropped_or_kept = self._scan_large_binary(path, fh, ref, kind, size)
            if dropped_or_kept[1]:  # it has a key, so it is gone
                return dropped_or_kept
            fh.seek(0)
            if _holds_named_text(fh, ref):
                hash_before = dropped_or_kept[0]["hash_before_redaction"]
                masked = self._mask_named_in_text(fh, ref, kind, size, file_mode, hash_before)
                if masked is not None:
                    return masked
            return dropped_or_kept
        before = hashlib.sha256()
        findings: list[dict[str, Any]] = []
        offset = 0
        for segment in _text_segments(fh, before):
            findings.extend(self._span_findings(segment, _RULES, kind, ref, offset))
            offset += len(segment)
        hash_before = "sha256:" + before.hexdigest()
        if not findings:
            return (
                self._target(
                    kind, ref, bytes_scanned=size, findings=[],
                    hash_before=hash_before, hash_after=hash_before,
                ),
                [],
                0,
            )
        fh.seek(0)
        after = hashlib.sha256()
        written = 0

        def redacted() -> Iterator[bytes]:
            nonlocal written
            for segment in _text_segments(fh, None):
                chunk = self._redact_text(segment).encode("utf-8")
                after.update(chunk)
                written += len(chunk)
                yield chunk

        self._replace(ref, redacted(), file_mode)
        return (
            self._target(
                kind, ref, bytes_scanned=size, findings=findings,
                hash_before=hash_before, hash_after="sha256:" + after.hexdigest(),
            ),
            findings,
            max(0, size - written),
        )

    def _mask_named_in_text(
        self, fh: BinaryIO, ref: str, kind: str, size: int, file_mode: int, hash_before: str
    ) -> tuple[dict[str, Any], list[dict[str, Any]], int] | None:
        """Mask what a name marks in text that has some bad bytes; only the values change.

        None when there is nothing to mask, or when the text cannot be read within the
        scan's limits: the file then stays as it is.
        """
        whole = size <= _STREAM_WINDOW_BYTES

        def segments() -> Iterator[str]:
            # A byte that is not UTF-8 becomes a lone surrogate, written back as it was.
            fh.seek(0)
            if whole:
                yield fh.read().decode("utf-8", errors="surrogateescape")
            else:
                yield from _text_segments(fh, None, "surrogateescape")

        findings: list[dict[str, Any]] = []
        offset = 0
        for segment in segments():
            # Each rule sees only what lies between the stray bytes.
            first_of_segment = len(findings)
            for reading in _readings(segment):
                seen = {f["byte_offset"] for f in findings[first_of_segment:]}
                for start, end in _between_stray_bytes(reading):
                    checkpoint()
                    piece = reading[start:end]
                    if end - start >= _SHORTEST_NAMED and not _names_nothing(piece):
                        matches = _matches(piece, _NAME_RULES)
                        if any(m[2] is _SCAN_LIMIT_RULE for m in matches):
                            return None
                        findings += (
                            f
                            for f in self._match_findings(
                                piece, matches, kind, ref, offset + start, None
                            )
                            if f["byte_offset"] not in seen
                        )
            offset += len(segment)
        if not findings:
            return None
        after = hashlib.sha256()
        written = 0

        def mask_pieces(segment: str) -> str:
            parts: list[str] = []
            done = 0
            for start, end in _between_stray_bytes(segment):
                checkpoint()
                piece = segment[start:end]
                if end - start < _SHORTEST_NAMED or _names_nothing(piece):
                    continue
                masked = _redact(piece, _NAME_RULES, self._strategy_for)
                if masked != piece:
                    parts += (segment[done:start], masked)
                    done = end
            parts.append(segment[done:])
            return "".join(parts)

        def redacted() -> Iterator[bytes]:
            nonlocal written
            for segment in segments():
                text = mask_pieces(segment)
                quoted = _quotes_read(text)
                if quoted != text:
                    masked = mask_pieces(quoted)
                    if masked != quoted:
                        text = _with_quotes_of(masked, text)
                if whole:  # quotes a JSON or YAML value that the marker would retype
                    text = keep_structure(ref, segment, text)
                chunk = text.encode("utf-8", errors="surrogateescape")
                after.update(chunk)
                written += len(chunk)
                yield chunk

        self._replace(ref, redacted(), file_mode)
        return (
            self._target(
                kind, ref, bytes_scanned=size, findings=findings,
                hash_before=hash_before, hash_after="sha256:" + after.hexdigest(),
            ),
            findings,
            max(0, size - written),
        )

    def _binary_findings(
        self, data: bytes, safe: int, kind: str, ref: str, base: int
    ) -> list[dict[str, Any]]:
        """Findings in the printable runs of *data* that start before *safe*.

        A run that starts later is seen whole in the next window.
        """
        findings: list[dict[str, Any]] = []
        for run in _BINARY_STRING_RE.finditer(data):
            checkpoint()
            if run.start() >= safe:
                break
            text = run.group().decode("ascii")
            findings += self._span_findings(
                text, _DROP_RULES, kind, ref, base + run.start(), "drop"
            )
        seen = {(f["rule_id"], f["byte_offset"]) for f in findings}
        for run in _BINARY_BLOCK_RE.finditer(data):
            if run.start() >= safe:
                break
            text = run.group().decode("ascii")
            matches = (
                m
                for m in _matches(text, _BINARY_BLOCK_RULES)
                if m[2]["id"] != "private-key" or _is_key_body(m[3], text, m[1])
            )
            findings += (
                f
                for f in self._match_findings(
                    text, matches, kind, ref, base + run.start(), "drop"
                )
                if (f["rule_id"], f["byte_offset"]) not in seen
            )
        return findings

    def _scan_large_binary(
        self, path: Path, fh: BinaryIO, ref: str, kind: str, size: int
    ) -> tuple[dict[str, Any], list[dict[str, Any]], int]:
        """String-scan a large binary in overlapping windows; drop it if it has a secret."""
        before = hashlib.sha256()
        findings: list[dict[str, Any]] = []
        for base, window, final in _byte_windows(fh, before):
            safe = len(window) if final else max(0, len(window) - _STREAM_OVERLAP_BYTES)
            findings.extend(self._binary_findings(window, safe, kind, ref, base))
        hash_before = "sha256:" + before.hexdigest()
        if not findings:
            return (
                self._target(
                    kind, ref, bytes_scanned=size, findings=[],
                    hash_before=hash_before, hash_after=hash_before, binary=True,
                ),
                [],
                0,
            )
        self._remove(path)
        logger.warning(
            "novafabric.secrets: binary artifact %s contains %d secret match(es) "
            "and was dropped from the capsule",
            ref, len(findings),
        )
        return (
            self._target(
                kind, ref, bytes_scanned=size, findings=findings,
                hash_before=hash_before, hash_after=_EMPTY_HASH, binary=True,
            ),
            findings,
            size,
        )

    def scan_and_redact_refs(
        self, refs: list[tuple[str, str]]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
        """Scan specific capsule-relative files (e.g. ones written after the main pass)."""
        targets: list[dict[str, Any]] = []
        findings: list[dict[str, Any]] = []
        removed = 0
        for ref, kind in refs:
            path = self._dir / ref
            if not path.is_file() or path.is_symlink():
                continue
            target, file_findings, file_removed = self._scan_artifact(path, ref, kind)
            targets.append(target)
            findings.extend(file_findings)
            removed += file_removed
        return targets, findings, removed

    def redact_manifest(
        self, manifest: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
        """Redact every string value of a manifest before it is written as capsule.yaml.

        Text-level redaction of serialized YAML is unsafe: a secret that is a whole
        scalar would become ``[REDACTED:...]``, which YAML parses as a list. So the
        values are redacted in the data structure, and the findings are reported
        against the YAML the manifest would otherwise have serialized to. String
        mapping *keys* are redacted too: the findings already count a key-shaped
        secret in a key, so leaving it in place would report a redaction that
        never happened.
        Returns ``(redacted_manifest, target, findings)``; the input is not mutated.
        """
        from novafabric import _fast_yaml  # noqa: PLC0415

        flagged: list[tuple[str, str]] = []
        strategy = self._strategy_for(str(_FLAG_RULE["id"]))

        # Before anything is hashed: a password is guessable, so a digest of the
        # manifest that still held it would let a reader test candidates.
        manifest = _mask_argv_lists(manifest, strategy, flagged)
        before = _fast_yaml.dump(manifest)
        findings = self._text_findings(before, "capsule-yaml", "capsule.yaml")
        at = 0
        for secret, marker in flagged:
            at = max(before.find(marker, at), 0)
            findings.append(self._finding(
                _FLAG_RULE, "capsule-yaml", "capsule.yaml", at, secret, strategy
            ))
            at += len(marker)

        #: Values a key, or the item before them, marks: a text rule may not read them.
        unread: list[tuple[str, str]] = []

        def _field(key: Any, value: Any) -> Any:
            masked = _mask_password_field(key, value, self._strategy_for)
            if masked is not value:
                rule = "password-field" if _PASSWORD_KEY_RE.search(key) else "credential-field"
                unread.append((rule, value))
            return masked

        def _walk(value: Any, name: Any = None) -> Any:
            if isinstance(value, str):
                if isinstance(name, str):
                    named = _redact_named(name, value, self._strategy_for)
                    if named != value:
                        marked = _MARKED_RULE_RE.findall(named)
                        # A shape, such as an AWS secret key, is no value a person chose.
                        if not marked or any(r in _GUESSABLE_RULES for r in marked):
                            unread.append(("named-secret-value", value))
                        value = named
                return self._redact_text(value)
            if isinstance(value, dict):
                pairs = list(value.items())
                return {
                    _walk(k): _field(k, _walk(v, _naming(k, pairs[i - 1] if i else None)))
                    for i, (k, v) in enumerate(pairs)
                }
            if isinstance(value, list):
                return [_walk(v, value[i - 1] if i else None) for i, v in enumerate(value)]
            return value

        redacted = _walk(manifest)
        if scan_text_rule_ids(_fast_yaml.dump(redacted)):  # the last gate would refuse this
            masked: list[tuple[str, str]] = []
            redacted = _mask_named_lines(redacted, self._strategy_for, masked)
            # The text findings above normally name these; without one the digest would stay.
            if not _holds_chosen_value(findings):
                for rule_id, secret in masked:
                    findings.append(self._finding(
                        {"id": rule_id, "severity": rule_severity(rule_id)},
                        "capsule-yaml", "capsule.yaml", max(before.find(secret), 0), secret,
                        self._strategy_for(rule_id),
                    ))

        def _note(rule_id: str, secret: str) -> None:
            findings.append(self._finding(
                {"id": rule_id, "severity": rule_severity(rule_id)},
                "capsule-yaml", "capsule.yaml", max(before.find(secret), 0), secret,
                self._strategy_for(rule_id),
            ))

        def _replace_held(rule_id: str, secret: str) -> str:
            _note(rule_id, secret)
            return _replacement(rule_id, self._strategy_for(rule_id), secret)

        # The line a text rule reads may not name what a key or the item before masked: as above.
        if unread and not _holds_chosen_value(findings):
            for rule_id, secret in unread:
                _note(rule_id, secret)

        # After the rules, so that what they mask keeps their name and their marker.
        redacted = _mask_held_secrets(redacted, _replace_held)
        after = _fast_yaml.dump(redacted)
        target = self._target(
            "capsule-yaml", "capsule.yaml",
            bytes_scanned=len(before.encode()),
            findings=findings,
            hash_before=_sha256(before.encode()),
            hash_after=_sha256(after.encode()),
        )
        return redacted, target, findings

    def assert_manifest_clean(self, manifest: dict[str, Any]) -> str:
        """Last gate before ``capsule.yaml`` is written and sealed; returns its YAML.

        The manifest is redacted by :meth:`redact_manifest` before it is first
        written, but the final manifest gains ``evidence_digests`` afterwards -- a
        map keyed by capsule file paths. This checks the *final* manifest twice:
        every string key and value on its own (YAML line-folding can split a long
        scalar, so the serialized text alone is not enough), and the exact YAML
        text that will be written. Any match raises :class:`ResidualSecretError`;
        the caller must not seal. Returns the checked text so the bytes written
        are the bytes checked.
        """
        from novafabric import _fast_yaml  # noqa: PLC0415

        hits: list[str] = []

        def _walk(value: Any) -> None:
            if isinstance(value, str):
                hits.extend(scan_text_rule_ids(value))
            elif isinstance(value, dict):
                for k, v in value.items():
                    _walk(k)
                    _walk(v)
            elif isinstance(value, list):
                for v in value:
                    _walk(v)

        _walk(manifest)
        text = _fast_yaml.dump(manifest)
        hits.extend(scan_text_rule_ids(text))
        if hits:
            raise ResidualSecretError("capsule.yaml", hits)
        return text

    def residual_scan(self, proof: dict[str, Any]) -> dict[str, Any]:
        """Rescan every file of the finished capsule and fold the result into ``proof``.

        ADR-0009 promises that every byte written to the capsule is scanned. The
        main pass runs before late files exist (``lineage.jsonl``, ``replay.yaml``,
        the C2PA marker) and before ADR-0135 maskers rewrite files, so this pass
        runs last -- after every write, before the proof is written and before
        ``evidence_digests`` bind the bytes. Semantics are ADR-0009's own:
        redact-and-record. A residual in a text file is redacted in place; a
        binary carrying one is dropped; each residual is an ordinary finding
        (``match_hash`` unchanged) against the file's existing target.

        Reconciliation keeps the proof truthful about the final bytes:

        * an existing target keeps ``hash_before_redaction`` (the original
          bytes) and gets ``hash_after_redaction`` = the bytes now on disk;
        * a file no target names yet (e.g. ``replay.yaml``) gets a target of
          its own -- kind :data:`OTHER_FILE_KIND` unless a list names it;
        * ``residual_check`` (additive, optional) records the pass itself.

        Excluded: ``capsule.yaml`` (see :meth:`assert_manifest_clean`), the
        proof itself, and ``.seal/``. Returns a new, re-chained proof.
        """
        targets = [dict(t) for t in proof.get("targets", [])]
        by_ref = {t["ref"]: t for t in targets}
        new_findings: list[dict[str, Any]] = []
        residual_refs: list[str] = []
        reconciled_refs: list[str] = []
        files = rescanned_bytes = removed = 0

        for path, ref, kind, structured in list(self._all_capsule_files()):
            if structured:
                target, found, gone = self._scan_structured(path, ref, kind)
            else:
                target, found, gone = self._scan_artifact(path, ref, kind)
            files += 1
            rescanned_bytes += int(target["bytes_scanned"])
            removed += gone
            new_findings.extend(found)
            if found:
                residual_refs.append(str(target["ref"]))
            if _fold_target(targets, by_ref, target, found):
                reconciled_refs.append(str(target["ref"]))

        # A folder this walk could not read and the main pass had not named.
        targets.extend(self._skipped_folders(set(by_ref)))

        if residual_refs:
            logger.warning(
                "novafabric.secrets: residual pass redacted %d match(es) the earlier "
                "passes missed, in %s",
                len(new_findings), ", ".join(residual_refs),
            )
        out = dict(proof)
        all_findings = list(proof.get("findings", [])) + new_findings
        out["targets"] = targets
        out["findings"] = all_findings
        out["findings_count"] = {
            "total": len(all_findings), "by_severity": _count_by_severity(all_findings)
        }
        out["bytes_scanned"] = sum(int(t["bytes_scanned"]) for t in targets)
        out["bytes_redacted"] = int(proof.get("bytes_redacted", 0)) + max(0, removed)
        out.pop("chain_hash", None)
        # The proof is itself written into the capsule. Its free-text fields --
        # an ADR-0135 masker's `replacement`, a ref -- come from code that is not
        # the scanner, so they get the same rules. Digests, ULIDs and counts cannot
        # match (the bare-hex/alnum rules are bounded and `sha256:`-guarded).
        out, scrubbed = _redact_strings(out)
        if scrubbed:
            logger.warning(
                "novafabric.secrets: %d string(s) in redaction-proof.json matched a "
                "rule and were masked before it was written",
                scrubbed,
            )
        out["residual_check"] = {
            "files_rescanned": files,
            "bytes_rescanned": rescanned_bytes,
            "residual_findings": len(new_findings),
            "residual_refs": residual_refs,
            "reconciled_refs": reconciled_refs,
            "proof_strings_redacted": scrubbed,
        }
        return recompute_chain_hash(out)

    def fold_rescan(
        self,
        proof: dict[str, Any],
        target: dict[str, Any],
        findings: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Fold a second scan of an already-recorded target into ``proof``.

        Unlike :func:`merge_scan_results`, which *replaces* a target, this keeps the
        first scan's ``hash_before_redaction`` and findings, adds the new findings,
        and moves ``hash_after_redaction`` to the rescanned bytes. Used for the
        manifest after ADR-0135 maskers ran over it. Returns a re-chained proof.
        """
        out = dict(proof)
        targets = [dict(t) for t in proof.get("targets", [])]
        by_ref = {t["ref"]: t for t in targets}
        _fold_target(targets, by_ref, target, findings)
        all_findings = list(proof.get("findings", [])) + list(findings)
        out["targets"] = targets
        out["findings"] = all_findings
        out["findings_count"] = {
            "total": len(all_findings), "by_severity": _count_by_severity(all_findings)
        }
        out["bytes_scanned"] = sum(int(t["bytes_scanned"]) for t in targets)
        return recompute_chain_hash(out)

    def _files_read(self) -> list[str]:
        """The capsule files :meth:`scan_and_redact` reads, as they are listed now."""
        refs = [name for name, _ in _SCAN_TARGETS if os.path.lexists(self._dir / name)]
        return refs + [ref for _path, ref, _kind in self._artifact_targets()]

    def scan_and_redact(self) -> dict[str, Any]:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        findings: list[dict[str, Any]] = []
        targets: list[dict[str, Any]] = []
        total_bytes_scanned = 0
        total_bytes_redacted = 0

        if self._staged is not None:
            self._staged.watch(self._files_read)
            self._refuse_unread()

        for filename, kind in _SCAN_TARGETS:
            checkpoint()
            path = self._dir / filename
            if not os.path.lexists(path):
                continue
            target, file_findings, removed = self._scan_structured(path, filename, kind)
            targets.append(target)
            findings.extend(file_findings)
            total_bytes_scanned += target["bytes_scanned"]
            total_bytes_redacted += removed

        artifacts = list(self._artifact_targets())
        self._refuse_unread()
        if self._all_streams:
            artifacts += list(iter_other_targets(self._dir, self._unread.add))
        targets.extend(self._skipped_folders(set()))
        for path, ref, kind in artifacts:
            checkpoint()
            target, file_findings, removed = self._scan_artifact(path, ref, kind)
            targets.append(target)
            findings.extend(file_findings)
            total_bytes_scanned += target["bytes_scanned"]
            total_bytes_redacted += removed

        by_severity = _count_by_severity(findings)

        proof: dict[str, Any] = {
            "schema_version": "0.1.0",
            "proof_id": new_ulid(),
            "capsule_run_id": self._run_id,
            "created_at": now,
            "scanner": {
                "name": "novafabric.secrets",
                # 0.4.0: file-name check, residual pass (`residual_check`).
                "version": "0.4.0",
                "engine": "regex",
                "engine_version": "0.2.0",
            },
            "packs": [{
                "name": PACK_NAME,
                "version": PACK_VERSION,
                "rules_count": len(_RULES),
                "rules_hash": _PACK_RULES_HASH,
            }],
            "targets": targets,
            "findings_count": {"total": len(findings), "by_severity": by_severity},
            "findings": findings,
            "bytes_scanned": total_bytes_scanned,
            "bytes_redacted": max(0, total_bytes_redacted),
        }
        if self._overrides:
            proof["redaction_strategy_overrides"] = [
                {
                    "rule_id": rid,
                    "strategy": strat,
                    "rationale": "applied via --strategy-override",
                }
                for rid, strat in sorted(self._overrides.items())
            ]
        checkpoint()
        return recompute_chain_hash(proof)

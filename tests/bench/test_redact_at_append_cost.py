"""What redacting a record when it is appended would cost the capture path (measurement).

A capture hook serialises a record and appends it to a stream; the secret scanner masks it
only at finalize, so a run killed before finalize leaves the raw record on disk. Masking at
append closes that window at the cost this file measures: the time ``redact_record_line``
takes on one serialised record, by size, for a record that holds no secret (the worst case
for the scan: it cannot stop early) and one that holds several, set against the time the
hook already spends serialising and appending the same record.

It prints a table (run with ``-s``) and asserts only sanity (the secret is masked, the
clean record is unchanged). The decision numbers are in the printed table, not in an
assertion, until a budget is chosen from them.
"""

from __future__ import annotations

import json
import re
import statistics
import time
from pathlib import Path

import pytest

from novafabric.capture._line_append import append_line
from novafabric.capture.secrets import _RULES, redact_record_line

_PROSE = (
    "The scheduler places each job on the node with the most free memory, then retries the "
    "launch twice before it gives up and reports the failure to the operator. "
)
_CODE = (
    "def place(job, nodes):\n    best = max(nodes, key=lambda n: n.free_mb)\n"
    "    return best if best.free_mb >= job.need_mb else None\n"
)
_SECRETS = (
    " Authorization: Bearer sk-proj-abcdefghijklmnopqrstuvwxyz0123456789ABCDEFGHIJ "
    " AKIAIOSFODNN7EXAMPLE  ghp_abcdefghijklmnopqrstuvwxyz0123456789 "
)

_SIZES = [1_000, 16_000, 128_000, 1_000_000]


def _record(size: int, *, secrets: bool) -> str:
    body = ""
    while len(body) < size:
        body += _PROSE + _CODE
    body = body[:size] + (_SECRETS if secrets else "")
    record = {
        "gen_ai.system": "openai",
        "gen_ai.request.model": "gpt-4o",
        "gen_ai.request.messages": [
            {"role": "system", "content": "You are a careful assistant."},
            {"role": "user", "content": body},
        ],
        "gen_ai.usage.input_tokens": size // 4,
        "timestamp": "2026-12-23T10:00:00Z",
    }
    return json.dumps(record, separators=(",", ":"))


def _best_of(fn, repeats: int) -> float:  # type: ignore[no-untyped-def]
    samples = []
    for _ in range(repeats):
        t0 = time.perf_counter()
        fn()
        samples.append(time.perf_counter() - t0)
    return statistics.median(samples)


def test_the_cost_of_redacting_a_record_at_append(tmp_path: Path) -> None:
    rows = []
    for size in _SIZES:
        clean = _record(size, secrets=False)
        dirty = _record(size, secrets=True)
        repeats = 40 if size <= 16_000 else 9
        serialise = _best_of(lambda: json.dumps(json.loads(clean), separators=(",", ":")), repeats)
        with open(tmp_path / f"s{size}.jsonl", "a+b") as fh:
            payload = (clean + "\n").encode()
            append = _best_of(lambda: append_line(fh, payload), repeats)
        redact_clean = _best_of(lambda: redact_record_line(clean), repeats)
        redact_dirty = _best_of(lambda: redact_record_line(dirty), repeats)
        rows.append((size, serialise, append, redact_clean, redact_dirty))
        assert redact_record_line(clean) == clean
        masked = redact_record_line(dirty)
        assert "sk-proj-abcdefghijklmnop" not in masked
        assert "AKIAIOSFODNN7EXAMPLE" not in masked

    print("\nREDACT-AT-APPEND COST (median per record, ms)")
    print(f"{'record bytes':>12} {'dumps+loads':>12} {'append':>8} {'redact clean':>13} "
          f"{'redact w/ secrets':>18} {'redact/append':>14}")
    for size, ser, app, rc, rd in rows:
        print(f"{size:>12} {ser * 1e3:>12.3f} {app * 1e3:>8.3f} {rc * 1e3:>13.3f} "
              f"{rd * 1e3:>18.3f} {rc / max(app, 1e-9):>13.0f}x")
    # A run of mixed records, to put the per-record cost on the scale of a run.
    mix = [(1_000, 400), (16_000, 80), (128_000, 15), (1_000_000, 1)]
    total = 0.0
    for size, count in mix:
        row = next(r for r in rows if r[0] == size)
        total += row[3] * count
    print(f"a run of {sum(c for _, c in mix)} records "
          f"({', '.join(f'{c}x{s}B' for s, c in mix)}): redacting them all = {total * 1e3:.0f} ms")
    assert total > 0


@pytest.mark.parametrize("size", [1_000, 128_000])
def test_redacting_a_masked_record_again_changes_nothing(size: int) -> None:
    """Finalize scans the stream again: a record masked at append must survive that unchanged."""
    once = redact_record_line(_record(size, secrets=True))
    assert redact_record_line(once) == once


# ── option 1: a prefilter on the rules' anchors (a prototype, to measure) ────────────────────
#
# Every rule of the pack needs a literal (a prefix, a keyword) or, for the three generic ones,
# a run of 32+ letters and digits. If a record has none of them, no rule can match and the
# full redaction is skipped. The pack also sees through control sequences that a writer
# slipped between a token's characters, so a record holding one (or an escape that spells one)
# is never skipped. This is a prototype of the check, not the production design.

_SEQUENCE_STARTERS = r"[\x01-\x08\x0e-\x1f\x7f\x9b\x9d]|\\{1,8}(?:u001[bB]|x1[bB]|033|e)"
_ANCHORS = (
    r"nvfk_|nvwh_|sk-|hf_|r8_|[ps]k-lf-|ls__|wcs_|qdrant_|pc(?:key|sk)_"
    r"|A3T|AKIA|ASIA|ABIA|ACCA|gh[pousr]_|github_pat_|-----BEGIN |eyJ|xox|AIza|glpat|[sr]k_live"
    r"|(?i:secret[_-]?access[_-]?key|aws[_-]?secret[_-]?key|authorization|bearer|access_token)"
    r"|(?i:key|token|secret|password|sig|signature|code|x-amz-credential)(?:=|%(?:25)*3[dD])"
    r"|(?i:pass(?:word|wd|phrase)|secret|token|key)[ \t]{0,4}[:=]"
    r"|(?i:pass(?:word|wd|phrase))\\{0,8}[\"']"
    r"|(?i:token|secret|api[_\-]?key)\\{0,8}[\"']"
    r"|://[^\s/?#\"<>\\]*[:@]|%(?:25)*3[aA](?:%(?:25)*2[fF]|/){2}"
    r"|[A-Za-z0-9]{32}"
    r"|lsv2_|npm_|pypi-|dapi|SG\.|GOCSPX-|ya29\.|hv[sb]\.|AGE-SECRET-KEY|xai-"
    r"|(?i:basic|cookie)|api\.telegram\.org|[0-9]{6}:AA|hooks\.slack|discord|webhook\.office|outlook\.office"
    r"|curl|mysql|mariadb|sshpass|:(?:5432|5433|6432|6543):|_(?:PASS|PWD)|SIGNING_KEY|AccountKey"
    r"|(?i:auth|token)\\{0,8}[\"']|_auth"
)
_NEEDS_THE_PACK = re.compile(_SEQUENCE_STARTERS + "|" + _ANCHORS)


def _prefiltered_redact(line: str) -> str:
    return redact_record_line(line) if _NEEDS_THE_PACK.search(line) else line


_POSITIVES = {
    "novafabric-api-key": ("nvfk" + "_abcd1234_Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0OpAs2Df4Gh"),
    "novafabric-webhook-secret": ("nvwh" + "_abcd1234_Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0OpAs2Df4Gh"),
    "anthropic-api-key": ("sk-a" + "nt-api03-Synth-20261214-Zz9yXx8wVv7uUt6sSr5qQp4oNn3mLk2jJh1gGf"),
    "openai-api-key": ("sk-p" + "roj-Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0OpAs2Df4Gh"),
    "huggingface-token": ("hf_Z" + "q7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0OpAs2Df4Gh"),
    "replicate-api-key": ("r8_Z" + "q7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0OpAs2D"),
    "langfuse-key": ("sk-l" + "f-Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0OpAs2D"),
    "langsmith-key": ("ls__" + "Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0OpAs2Df4GhQw12"),
    "weaviate-api-key": ("wcs_" + "Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0OpAs2D"),
    "qdrant-api-key": ("qdra" + "nt_Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0OpAs2D"),
    "aws-access-key-id": ("AKIA" + "QZ7XK2M4PZT3W6RN"),
    "aws-secret-access-key": ("aws_" + "secret_access_key=") + (("Ab3d" + "Ef6hIj/+") * 4)[:40],
    "github-token": "ghp_" + "Ab3dEf6hIj" * 3 + "Kl3mNp",
    "github-fine-grained-pat": ("gith" + "ub_pat_Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0OpAs2Df4Gh"),
    "cohere-api-key": ("Zq7R" + "t9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0OpAs2Df4Gh"),
    "together-api-key": ("3fa9" + "c1d27b8e4a6f") * 4,
    "pinecone-api-key": ("pcsk" + "_Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0OpAs2Df4Gh"),
    "mistral-api-key": ("Zq7R" + "t9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0O"),
    "url-password": ("redi" + "s://u:Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui@h/0"),
    "groq-api-key": ("gs" + "k_" + "Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0OpAs2Df4Gh"),
    "perplexity-api-key": ("pp" + "lx-Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0OpAs2Df4Gh"),
    "together-prefixed-key": ("tg" + "p_v1_Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0OpAs2Df4Ghj-_"),
    "url-token-userinfo": ("http" + "s://Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3@h/0"),
    "private-key": ("----" + "-BEGIN PRIVATE KEY-----\nMIIEvZq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0OpAs2Df4Gh\n"),
    "jwt": ("eyJZ" + "q7Rt9Lm2Nb4.eyJVc6Xz8Qw1Er3.Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5U"),
    "slack-token": ("xoxb" + "-000000000000-Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3"),
    "google-api-key": ("AIza" + "Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0OpAs2D"),
    "gitlab-token": ("glpa" + "t-Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5U"),
    "stripe-live-key": ("sk_l" + "ive_Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5U"),
    "bearer-token": ("Auth" + "orization: Bearer Zx9Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5U"),
    "url-access-token": ("http" + "s://h/cb?access_token=Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5U"),
    "url-credential": ("http" + "s://h/cb?api-key=Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5U"),
    "encoded-url-credential": ("http" + "s%3A%2F%2Fh%2Fcb%3Fapi-key%3DZq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5U"),
    "encoded-url-password": ("redi" + "s%3A%2F%2Fu%3AZq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui%40h%2F0"),
    "named-secret-value": ("client_" + "secret: Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5U"),
    "password-field": ('{"pass' + 'word": "Zq7Rt9Lm2Nb4Vc6Xz8Qw1"}'),
    "credential-field": ('{"access' + 'Token": "Zq7Rt9Lm2Nb4Vc6Xz8Qw1"}'),
    "api-key-field": ('{"api' + 'Key": "Zq7Rt9Lm2Nb4Vc6Xz8Qw1"}'),
    "split-bearer-token": ("Auth" + "orization: Bearer ab'Zq7Rt9Lm2Nb4Vc6Xz8Qw1"),
    "split-api-key": ("s" + "k-ab'Zq7Rt9Lm2Nb4Vc6Xz8Qw1"),
    "langsmith-api-key": ("lsv2" + "_pt_Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5U"),
    "github-app-installation-token": ("gh" + "s_123456_eyJZq7Rt9Lm2Nb4.Vc6Xz8Qw1Er3.Ty5Ui0OpAs2Df4Gh"),
    "npm-token": ("np" + "m_Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0OpAs2D"),
    "pypi-token": ("pypi-" + "AgE" + "Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0OpAs2Df4Gh" * 2),
    "databricks-token": ("da" + "pi" + "3fa9c1d27b8e4a6f" * 2),
    "sendgrid-api-key": ("S" + "G.Zq7Rt9Lm2Nb4Vc6Xz8Qw1E.Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0OpAs2Df4GhJk3"),
    "google-oauth-client-secret": ("GOC" + "SPX-Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3"),
    "google-oauth-access-token": ("ya2" + "9.Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0OpAs2Df4Gh"),
    "vault-token": ("hv" + "s.Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5U"),
    "age-secret-key": ("AGE-SECRET-" + "KEY-1" + "QPZRY9X8GF2TVDW0S3JN54KHCE6MUA7L" * 2),
    "xai-api-key": ("xa" + "i-" + "Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0OpAs2Df4Gh" * 2),
    "openai-userless-key": ("sk-" + "None-Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5U"),
    "basic-auth-header": ("Auth" + "orization: Basic dXNlcjpwYXNzd29yZA=="),
    "cookie-header": ("Coo" + "kie: sid=Zq7Rt9Lm2Nb4Vc6Xz8Qw1"),
    "telegram-bot-token": ("https://api.telegram.org/" + "bot123456789:Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0OpAs2D"),
    "webhook-url-secret": ("https://hooks.slack.com/" + "services/T000/B000/Zq7Rt9Lm2Nb4Vc6Xz8Qw1"),
    "curl-user-password": ("cu" + "rl -u alice:Zq7Rt9Lm2Nb4Vc6X"),
    "curl-cookie": ("cu" + "rl -b 'sid=Zq7Rt9Lm2Nb4Vc6Xz8Qw1' https://h.example/"),
    "cookie-jar": ("cook" + "ies={'session': 'Zq7Rt9Lm2Nb4Vc6Xz8Qw1'}"),
    "sshpass-password": ("ssh" + "pass -p Zq7Rt9Lm2Nb4Vc6X ssh u@h"),
    "mysql-password": ("my" + "sql -u root -pZq7Rt9Lm2Nb4Vc6X"),
    "pgpass-line": ("localhost:5432:db:alice:" + "Zq7Rt9Lm2Nb4Vc6X"),
    "env-secret-value": ("DB_" + "PASS=Zq7Rt9Lm2Nb4Vc6X"),
    "docker-auth": ('{"au' + 'th": "dXNlcjpwYXNzd29yZGFiY2RlZmdo"}'),
    "npmrc-auth": ("//r.example/:_au" + "th=Zq7Rt9Lm2Nb4Vc6X"),
}


def test_the_prefilter_never_skips_a_record_the_pack_would_change() -> None:
    """Soundness over one real sample per rule, bare, in prose, in JSON and behind a sequence."""
    assert set(_POSITIVES) == {rule["id"] for rule in _RULES}
    misses = []
    for rule_id, value in _POSITIVES.items():
        for text in (
            value,
            "note " + value + " end",
            json.dumps({"content": "see " + value + " now"}, separators=(",", ":")),
            "x " + value[:5] + "\x1b[1m" + value[5:] + " z",
        ):
            if redact_record_line(text) != text and _prefiltered_redact(text) != redact_record_line(text):
                misses.append((rule_id, text[:60]))
    assert misses == []


def test_the_cost_of_a_prefiltered_record() -> None:
    rows = []
    for size in _SIZES:
        clean = _record(size, secrets=False)
        # a clean record that carries a hex digest per KB (a generic rule's shape)
        body = json.loads(clean)
        text = body["gen_ai.request.messages"][1]["content"]
        step = 1000
        text = "".join(
            text[i : i + step] + " sha256:" + "3fa9c1d27b8e4a6f" * 4 + " "
            for i in range(0, len(text), step)
        )
        body["gen_ai.request.messages"][1]["content"] = text
        digested = json.dumps(body, separators=(",", ":"))
        repeats = 40 if size <= 16_000 else 9
        pre_clean = _best_of(lambda: _prefiltered_redact(clean), repeats)
        full_clean = _best_of(lambda: redact_record_line(clean), repeats)
        pre_digested = _best_of(lambda: _prefiltered_redact(digested), repeats)
        assert _prefiltered_redact(clean) == clean
        rows.append((size, full_clean, pre_clean, pre_digested))
    print("\nOPTION 1: PREFILTER (median per record, ms)")
    print(f"{'record bytes':>12} {'full redact':>12} {'prefilter, clean':>17} "
          f"{'speed-up':>9} {'with a digest/KB':>17}")
    for size, full, pre, dig in rows:
        print(f"{size:>12} {full * 1e3:>12.3f} {pre * 1e3:>17.3f} "
              f"{full / max(pre, 1e-9):>8.0f}x {dig * 1e3:>17.3f}")
    mix = [(1_000, 400), (16_000, 80), (128_000, 15), (1_000_000, 1)]
    total = sum(next(r for r in rows if r[0] == size)[2] * count for size, count in mix)
    print(f"the same run of {sum(c for _, c in mix)} records, clean, prefiltered: "
          f"{total * 1e3:.0f} ms")
    assert total > 0

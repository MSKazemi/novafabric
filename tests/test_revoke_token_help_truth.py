"""`nova server revoke-token` says where its revocation goes (A13, step 1).

The help used to claim the command marked the token in "the server's audit
table". It writes to ``<key-stem>-tokens.db`` beside the key on the host where
it runs; a server reads only the file beside its own key path. These tests pin
the corrected wording and the store location the wording names.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import pytest

pytest.importorskip("jwt")

from _help_assert import assert_flag_in_help  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from novafabric.cli.main import app  # noqa: E402
from novafabric.cli.server import revoke_token_cmd  # noqa: E402

runner = CliRunner()

_REPO = Path(__file__).resolve().parent.parent


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def _revoke_section() -> str:
    doc = (_REPO / "docs" / "cli-reference.md").read_text(encoding="utf-8")
    start = doc.index("### nova server revoke-token")
    end = doc.index("\n---", start)
    return _flat(doc[start:end])


def test_help_no_longer_claims_the_servers_audit_table() -> None:
    doc = _flat(revoke_token_cmd.__doc__ or "")
    assert "server's audit table" not in doc
    assert "<key-stem>-tokens.db" in doc


def test_help_states_the_cross_host_limit() -> None:
    doc = _flat(revoke_token_cmd.__doc__ or "")
    assert "never sees this revocation" in doc
    assert "Scope: single server." not in doc


def test_cli_reference_matches_the_help() -> None:
    section = _revoke_section()
    assert "token audit table" not in section
    assert "<key-stem>-tokens.db" in section
    assert "never sees the revocation" in section
    # Server-registry revocation is built now (--server calls the admin route);
    # the doc names the flag and the route and no longer calls it planned.
    assert "(planned)" not in section
    assert "--server URL" in section
    assert "POST /v0/admin/offline-tokens/{jti}/revoke" in section


def test_help_names_the_server_route() -> None:
    doc = _flat(revoke_token_cmd.__doc__ or "")
    assert "--server" in doc
    assert "POST /v0/admin/offline-tokens/{jti}/revoke" in doc
    assert "planned" not in doc


def test_operator_guide_no_longer_calls_server_revocation_planned() -> None:
    guide = _flat((_REPO / "docs" / "operator-guide.md").read_text(encoding="utf-8"))
    assert "Server-side revocation is planned" not in guide
    assert "nova server revoke-token <jti> --server" in guide


def test_help_renders(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    result = runner.invoke(app, ["server", "revoke-token", "--help"])
    assert result.exit_code == 0, result.output
    assert "tokens.db" in result.output
    assert_flag_in_help(result, "--server")


def _issue(key: Path, subject: str) -> str:
    import jwt

    result = runner.invoke(
        app,
        ["server", "issue-token", "--subject", subject, "--roles", "reader",
         "--expires-in", "1d", "--key-path", str(key)],
    )
    assert result.exit_code == 0, result.output
    token = result.output.strip().splitlines()[-1].strip()
    return str(jwt.decode(token, options={"verify_signature": False})["jti"])


def _revoked(db: Path, jti: str) -> int:
    conn = sqlite3.connect(str(db))
    try:
        row = conn.execute(
            "SELECT revoked FROM token_audit WHERE token_id = ?", (jti,)
        ).fetchone()
    finally:
        conn.close()
    assert row is not None
    return int(row[0])


def test_revocation_lands_beside_the_key_named_by_either_half(tmp_path: Path) -> None:
    """The documented location: `<key-stem>-tokens.db`, whichever file of the pair is named."""
    key = tmp_path / "offline.pem"
    jti = _issue(key, "a@example.com")
    db = tmp_path / "offline-tokens.db"
    assert _revoked(db, jti) == 0

    result = runner.invoke(
        app, ["server", "revoke-token", jti, "--key-path", str(tmp_path / "offline.pub")]
    )
    assert result.exit_code == 0, result.output
    assert _revoked(db, jti) == 1


def test_revoking_on_a_host_without_the_store_fails(tmp_path: Path) -> None:
    """A key directory with no record of the jti (another host's copy) exits 1."""
    issuer = tmp_path / "issuer"
    jti = _issue(issuer / "offline.pem", "b@example.com")

    elsewhere = tmp_path / "server"
    elsewhere.mkdir()
    (elsewhere / "offline.pub").write_bytes((issuer / "offline.pub").read_bytes())

    result = runner.invoke(
        app, ["server", "revoke-token", jti, "--key-path", str(elsewhere / "offline.pub")]
    )
    assert result.exit_code == 1
    assert "not found" in result.output.lower()
    # The issuing host's record is untouched.
    assert _revoked(issuer / "offline-tokens.db", jti) == 0

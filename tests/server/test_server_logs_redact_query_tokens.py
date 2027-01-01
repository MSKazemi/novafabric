"""``nova server`` never writes a query-string credential to its logs.

The shared server authenticates with ``Authorization`` only, but its uvicorn access log is on, and
a client that sends ``?token=`` or ``?access_token=`` (a habit from URL-token tools) would have the
value written to the log with the request line. ``configure_logging`` runs on both launch paths
(``nova server start`` and the ``--workers`` factory), so it installs the redaction ``nova serve``
already uses.
"""

from __future__ import annotations

import logging
import logging.config
from collections.abc import Iterator

import pytest
import uvicorn.config

from novafabric.server.config import ApiKeysConfig, RateLimitsConfig, StepUpConfig, TlsConfig
from novafabric.server.request_id import configure_logging

CANARY = "nf-secret-0123456789abcdef"
CANARY2 = "nf-ticket-fedcba9876543210"


@pytest.fixture(autouse=True)
def _restore_logging() -> Iterator[None]:
    factory = logging.getLogRecordFactory()
    names = ("uvicorn", "uvicorn.error", "uvicorn.access", "uvicorn.asgi")
    saved = {n: (list(logging.getLogger(n).filters), list(logging.getLogger(n).handlers)) for n in names}
    yield
    configure_logging("text")  # as the other server tests leave it, then undo what it installed
    logging.setLogRecordFactory(factory)
    for n, (filters, handlers) in saved.items():
        logging.getLogger(n).filters[:] = filters
        logging.getLogger(n).handlers[:] = handlers


def _access_line(path: str) -> None:
    # uvicorn's access-log call shape: positional args, the status code an int.
    logging.getLogger("uvicorn.access").info(
        '%s - "%s %s HTTP/%s" %d', "127.0.0.1:5555", "GET", path, "1.1", 401
    )


@pytest.mark.parametrize("param", ["token", "access_token", "id_token", "ticket"])
def test_an_access_log_line_does_not_carry_the_credential(
    param: str, capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging()
    # uvicorn applies its own logging config when the server starts; the redaction survives it.
    logging.config.dictConfig(uvicorn.config.LOGGING_CONFIG)
    _access_line(f"/v0/capsules?limit=5&{param}={CANARY}&x=1")
    written = capsys.readouterr().out
    assert "/v0/capsules" in written  # the line is still written
    assert CANARY not in written
    assert f"{param}=[REDACTED]" in written


def test_a_second_call_does_not_stack_the_redaction(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging()
    configure_logging()
    logging.config.dictConfig(uvicorn.config.LOGGING_CONFIG)
    _access_line(f"/v0/x?token={CANARY2}")
    assert capsys.readouterr().out.count("[REDACTED]") == 1


def test_other_parameters_and_other_loggers_are_untouched(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging()
    logging.config.dictConfig(uvicorn.config.LOGGING_CONFIG)
    _access_line("/v0/capsules?limit=5&workspace=ws-1")
    assert "/v0/capsules?limit=5&workspace=ws-1" in capsys.readouterr().out


# -- both launch paths -------------------------------------------------------


class _Cfg:
    """The few fields ``nova server start`` and the factory read."""

    host = "127.0.0.1"
    port = 7433
    backend = "sqlite"
    db_path = None
    insecure_no_auth = True
    i_know_this_is_public = False
    i_accept_shared_capsule_store = False
    local_token = None
    api_keys = ApiKeysConfig()

    class oidc:
        enabled = False

    tls = TlsConfig()
    step_up = StepUpConfig()
    rate_limits = RateLimitsConfig()
    offline_key_path = None


def test_nova_server_start_redacts_before_uvicorn_serves(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from typer.testing import CliRunner

    from novafabric.cli.main import app

    monkeypatch.setattr("novafabric.server.config.load_config", lambda c, **_kw: _Cfg())
    monkeypatch.setattr("novafabric.server.app.create_app", lambda cfg: object())
    monkeypatch.setattr("novafabric.server.config.check_tls_config", lambda cfg: (None, None))

    def _serving(app_obj: object, **kwargs: object) -> None:
        # uvicorn applies its logging config, then writes an access line per request.
        logging.config.dictConfig(uvicorn.config.LOGGING_CONFIG)
        _access_line(f"/v0/capsules?access_token={CANARY}")

    monkeypatch.setattr(uvicorn, "run", _serving)
    done = CliRunner().invoke(app, ["server", "start"])
    assert done.exit_code == 0, done.output
    assert CANARY not in done.output
    assert "access_token=[REDACTED]" in done.output


def test_the_workers_factory_redacts_in_each_worker(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from novafabric.server import factory

    monkeypatch.setattr(factory, "resolve_config", lambda path=None: _Cfg())
    monkeypatch.setattr("novafabric.server.app.create_app", lambda cfg: object())
    factory.make_app()
    logging.config.dictConfig(uvicorn.config.LOGGING_CONFIG)
    _access_line(f"/v0/capsules?token={CANARY}")
    written = capsys.readouterr().out
    assert CANARY not in written
    assert "token=[REDACTED]" in written

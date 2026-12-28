"""The TSA URL may hold credentials: the authority gets them, nothing that is kept does."""

from __future__ import annotations

import json
import logging
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from test_cli_export_evidence import (
    _make_capsule,
    _make_keypair,
    _make_mock_tsr_response,
    _mock_tsa_post,
    _read_manifest,
)
from typer.testing import CliRunner

from novafabric.cli import export_evidence
from novafabric.cli.main import app
from novafabric.compliance.export.finance import retention_collect as rc
from novafabric.compliance.export.finance.retention import timestamp_row
from novafabric.trust._rfc3161 import TimestampError, add_rfc3161_timestamp

runner = CliRunner()

# Built from pieces so that no secret-shaped literal is committed.
_PASSWORD = "s3cr" + "et-pw"
_KEY = "qk" + "7d1f0a"
_URL = f"https://user:{_PASSWORD}@tsa.example.com/tsr?api_key={_KEY}"
_SHOWN = "https://tsa.example.com/tsr"


def _assert_clean(text: str) -> None:
    text = text.replace("\n", "")  # the console wraps a long line, also inside a secret
    assert _PASSWORD not in text
    assert _KEY not in text


def _export(tmp_path: Path, *extra: str) -> tuple[Any, Path]:
    out = tmp_path / "evidence.zip"
    result = runner.invoke(
        app,
        [
            "export-evidence", str(_make_capsule(tmp_path)),
            "--key", str(_make_keypair(tmp_path)),
            "--output", str(out),
            "--timestamp",
            "--timestamp-url", _URL,
            *extra,
        ],
    )
    return result, out


def _assert_bundle_clean(bundle: Path) -> None:
    with zipfile.ZipFile(bundle) as zf:
        for name in zf.namelist():
            _assert_clean(zf.read(name).decode("utf-8", "replace"))


def test_the_bundle_records_the_url_without_its_secrets(tmp_path: Path) -> None:
    with patch("httpx.post", return_value=_mock_tsa_post(_make_mock_tsr_response(0))) as post:
        result, out = _export(tmp_path)

    assert result.exit_code == 0, result.output
    assert post.call_args.args[0] == _URL
    assert _read_manifest(out)["timestamp_tsa_url"] == _SHOWN
    _assert_bundle_clean(out)
    _assert_clean(result.output)


@pytest.mark.parametrize(
    "failure",
    [
        httpx.ConnectError(f"cannot connect to {_URL}"),
        httpx.RemoteProtocolError(f"Invalid URL in location header: /?api_key={_KEY}"),
        httpx.UnsupportedProtocol(f"unsupported protocol '{_PASSWORD}://'"),
    ],
    ids=["quotes-the-url", "quotes-the-reply", "quotes-the-scheme"],
)
def test_a_recorded_failure_holds_no_secret(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, failure: httpx.HTTPError
) -> None:
    with caplog.at_level(logging.DEBUG), patch("httpx.post", side_effect=failure):
        result, out = _export(tmp_path, "--timestamp-optional")

    assert result.exit_code == 0, result.output
    assert "tsa.example.com" in _read_manifest(out)["timestamp_failure_reason"]
    _assert_bundle_clean(out)
    _assert_clean(result.output + caplog.text)


def test_a_fatal_failure_prints_no_secret(tmp_path: Path) -> None:
    with patch("httpx.post", side_effect=httpx.ConnectError(f"cannot connect to {_URL}")):
        result, _ = _export(tmp_path)

    assert result.exit_code == 1, result.output
    _assert_clean(result.output)


def test_the_http_client_does_not_log_the_request_url(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # A real client over an in-memory transport: its own log line is what is tested.
    client = httpx.Client(transport=httpx.MockTransport(lambda _request: httpx.Response(401)))
    monkeypatch.setattr(
        httpx, "post", lambda url, **kwargs: client.post(url, content=kwargs["content"])
    )

    with caplog.at_level(logging.DEBUG), pytest.raises(TimestampError) as raised:
        add_rfc3161_timestamp(b"envelope", _URL)

    _assert_clean(str(raised.value) + caplog.text)
    # Only our own request is left out of the log.
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="httpx"):
        client.get("https://other.example.com/")
    assert "other.example.com" in caplog.text


def test_a_config_that_is_not_yaml_is_reported_without_its_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "config.yaml"
    config.write_text(f"evidence:\n  tsa_url: '{_URL}\n", encoding="utf-8")
    monkeypatch.setattr(export_evidence, "_CONFIG_FILE", config)

    with pytest.raises(export_evidence.TsaConfigError, match="cannot read") as raised:
        export_evidence._resolve_tsa_url(None)

    _assert_clean(str(raised.value))
    assert raised.value.__cause__ is None


@pytest.mark.parametrize(
    "extra",
    [
        {"timestamp_status": "ok", "timestamp_tsa_url": _URL},
        {"timestamp_status": "failed", "timestamp_failure_reason": f"TSA at {_URL!r} failed"},
    ],
    ids=["recorded-url", "recorded-reason"],
)
def test_the_retention_record_does_not_repeat_an_older_bundle(
    tmp_path: Path, extra: dict[str, str]
) -> None:
    bundle = tmp_path / "old.zip"
    manifest = {"bundle_id": "BND1", "subject": {"run_id": "run-1"}, **extra}
    with zipfile.ZipFile(bundle, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        if extra["timestamp_status"] == "ok":
            zf.writestr("manifest.dsse.tsr", _make_mock_tsr_response(0))

    _, _, facts = rc.read_bundle(bundle)

    _assert_clean(repr(facts) + repr(timestamp_row("old.zip", facts)))
    assert "tsa.example.com" in repr(facts)

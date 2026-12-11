"""`nova export-evidence --timestamp` stops on a config.yaml it cannot read.

Bug: ``_resolve_tsa_url`` read ``evidence.tsa_url`` from
``$NOVAFABRIC_HOME/config.yaml`` inside ``except Exception: pass``. A YAML typo,
an unreadable file or a wrong shape (``evidence: "https://..."``) was skipped
without a word, and the timestamp request went to ``NOVAFABRIC_TSA_URL`` or the
public default TSA instead of the one the operator configured. The bundle was
then written with that third party's token and the export exited 0.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from typer.testing import CliRunner

from novafabric.cli import export_evidence as mod
from novafabric.cli.main import app
from novafabric.trust._rfc3161 import DEFAULT_TSA_URL

runner = CliRunner()


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cfg = tmp_path / "config.yaml"
    monkeypatch.setattr(mod, "_CONFIG_FILE", cfg)
    monkeypatch.delenv("NOVAFABRIC_TSA_URL", raising=False)
    return cfg


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ("evidence:\n  tsa_url: https://qtsp.example/tsr\n bad: [indent\n", "cannot read"),
        ("- evidence\n- tsa_url\n", "not a YAML mapping"),
        ("evidence: https://qtsp.example/tsr\n", "'evidence'"),
        ("evidence:\n  tsa_url: ''\n", "evidence.tsa_url"),
        ("evidence:\n  tsa_url: 42\n", "evidence.tsa_url"),
    ],
)
def test_a_config_that_cannot_be_read_raises_instead_of_falling_through(
    config: Path, monkeypatch: pytest.MonkeyPatch, text: str, fragment: str
) -> None:
    config.write_text(text, encoding="utf-8")
    monkeypatch.setenv("NOVAFABRIC_TSA_URL", "https://env.example/ts")

    with pytest.raises(mod.TsaConfigError, match=re.escape(fragment)):
        mod._resolve_tsa_url(None)


def test_a_config_file_that_is_a_directory_raises(config: Path) -> None:
    config.mkdir()
    with pytest.raises(mod.TsaConfigError, match="cannot read"):
        mod._resolve_tsa_url(None)


@pytest.mark.parametrize(
    "text",
    ["", "server:\n  port: 4321\n", "evidence:\n", "evidence:\n  other: 1\n"],
)
def test_a_config_without_a_tsa_url_still_falls_through_to_the_default(
    config: Path, text: str
) -> None:
    config.write_text(text, encoding="utf-8")
    assert mod._resolve_tsa_url(None) == DEFAULT_TSA_URL


def test_the_flag_wins_over_a_broken_config(config: Path) -> None:
    config.write_text("evidence: [unclosed\n", encoding="utf-8")
    assert mod._resolve_tsa_url("https://cli.example/ts") == "https://cli.example/ts"


def test_export_with_a_broken_config_writes_nothing_and_contacts_no_tsa(
    config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config.write_text("evidence:\n  tsa_url: https://qtsp.example/tsr\n bad: [\n", "utf-8")
    key = tmp_path / "signing_key.pem"
    key.write_bytes(
        Ed25519PrivateKey.generate().private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    out = tmp_path / "bundle.zip"

    def _no_build(*_args: object, **_kwargs: object) -> Path:
        raise AssertionError("the bundle must not be built")

    def _no_tsa(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("no TSA may be contacted")

    monkeypatch.setattr(mod.EvidenceBundleBuilder, "build", _no_build)
    monkeypatch.setattr(mod, "_add_timestamp_to_bundle", _no_tsa)

    result = runner.invoke(
        app,
        [
            "export-evidence", str(capsule), "--key", str(key), "--output", str(out),
            "--timestamp",
        ],
    )

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    flat = result.output.replace("\n", " ")
    assert "cannot read" in flat
    assert "--timestamp-url" in flat
    assert not out.exists()

"""The two fingerprint commands of the air-gap guide agree for one key and tell two apart.

And they print what the verifiers say about the key they used."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from novafabric.export_blob.airgap import read_public_key

GUIDE = Path(__file__).resolve().parents[2] / "docs" / "ops" / "air-gapped-install.md"


def _command(key_file: str) -> str:
    found = re.findall(
        rf"^openssl pkey .*-in {re.escape(key_file)} .*\| sha256sum$",
        GUIDE.read_text(encoding="utf-8"),
        re.M,
    )
    assert len(found) == 1, found
    return str(found[0])


def _run(command: str, folder: Path) -> str:
    return subprocess.run(
        ["sh", "-c", command], cwd=folder, check=True, capture_output=True, text=True, timeout=60
    ).stdout


@pytest.mark.skipif(
    not (shutil.which("openssl") and shutil.which("sha256sum")), reason="needs openssl, sha256sum"
)
def test_the_fingerprints_match_only_for_the_same_key(tmp_path: Path) -> None:
    built, arrived = _command("airgap-signing.pem"), _command("airgap-signing.pub.pem")
    make = (
        "openssl genpkey -algorithm ed25519 -out airgap-signing.pem && "
        "openssl pkey -in airgap-signing.pem -pubout -out airgap-signing.pub.pem"
    )
    _run(make, tmp_path)
    mine = _run(built, tmp_path)
    assert re.fullmatch(r"[0-9a-f]{64}  -\n", mine)
    assert _run(arrived, tmp_path) == mine
    assert mine.split()[0] == read_public_key((tmp_path / "airgap-signing.pub.pem").read_bytes())[1]

    public = tmp_path / "airgap-signing.pub.pem"
    public.write_bytes(public.read_bytes().replace(b"\n", b"\r\n"))
    assert _run(arrived, tmp_path) == mine

    _run(make, tmp_path)
    assert _run(arrived, tmp_path) != mine

#!/usr/bin/env python3
"""Check a NovaFabric Acta receipt with a verifier NovaFabric did not write.

The verifier is ``@veritasacta/verify`` (Apache-2.0), published by the author of the receipt
draft. It shares no code with ``novafabric.envelopes.acta``. The script downloads that release
and its dependencies from the npm registry, refuses any archive whose SHA-512 differs from the
pin below, and unpacks them into a temporary directory: npm is not used and no install script
runs. It then captures a run, builds an Evidence Bundle, signs a receipt for it and requires:

* the verifier accepts its own published sample (it was installed correctly);
* it accepts the NovaFabric receipt under the signer's key (exit 0, ``valid``);
* it refuses, as failed and not merely as undecidable (exit 1), a receipt with a changed
  payload, a changed signature or a changed ``kid``, and the unchanged receipt under another key.

Run it on a disposable machine with Node 18 or later: it executes third-party code. It needs
the network for the download only. Exit 0: every check held. Exit 1: one did not.
"""

from __future__ import annotations

import argparse
import base64
import copy
import hashlib
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from collections.abc import Callable
from io import BytesIO
from pathlib import Path
from typing import Any

VERIFIER = "@veritasacta/verify"
_REGISTRY = "https://registry.npmjs.org"
_MAX_ARCHIVE_BYTES = 32 * 1024 * 1024

#: ``(name, version, SHA-512 as the registry publishes it)``: the verifier and everything it
#: imports. Read from the registry on 2026-12-24; all Apache-2.0, MIT or BSD-3-Clause.
PINS = (
    (
        VERIFIER,
        "0.11.1",
        "jeeoyo9W/+G+B+3a8+2eT7nW8TewH1+9sSO490tPu1KY1PSE4etpkfo8Q/WWyQ+aGaUPN2kSRZP/BTF8Ni3jBw==",
    ),
    (
        "@veritasacta/artifacts",
        "0.2.2",
        "US4B9FMXf3QSVSHmmOXusF0LJnOGUuRGw7/QEe9HWabgKZGeBOJVg8fmBQVEVtKbHr9MT9vaiVKvIwen6Fl2tA==",
    ),
    (
        "@noble/curves",
        "1.9.7",
        "gbKGcRUYIjA3/zCCNaWDciTMFI0dCkvou3TL8Zmy5Nc7sJ47a0jtOeZoTaMxkuqRo9cRhjOdZJXegxYE5FN/xw==",
    ),
    (
        "@noble/hashes",
        "1.8.0",
        "jCs9ldd7NwzpgXDIf6P3+NrHh9/sD6CQdxHyjQI+h/6rDNo88ypBxxz45UDuZHz9r3tNz7N/VInSVoVdtXEI4A==",
    ),
    (
        "ajv",
        "8.20.0",
        "Thbli+OlOj+iMPYFBVBfJ3OmCAnaSyNn4M1vz9T6Gka5Jt9ba/HIR56joy65tY6kx/FCF5VXNB819Y7/GUrBGA==",
    ),
    (
        "ajv-formats",
        "3.0.1",
        "8iUql50EUR+uUcdRQ3HDqa6EVyo3docL8g5WJ3FNcWmu62IbkGUue/pEyLBW8VGKKucTPgqeks4fIU1DA4yowQ==",
    ),
    (
        "fast-deep-equal",
        "3.1.3",
        "f3qQ9oQy9j2AhBe/H9VC91wLmKBCCU/gDOnKNAYG5hswO7BLKj09Hc5HYNz9cGI++xlpDCIgDaitVs03ATR84Q==",
    ),
    (
        "fast-uri",
        "3.1.9",
        "hS/0Wt3Ya043oKXs0sIxrMpKQITXhMLIrVAKKXi4gozGC9v7YRWVnXIZzjNPTO02M9BdxLCWqK1yRXgNziVyJQ==",
    ),
    (
        "json-schema-traverse",
        "1.0.0",
        "NM8/P9n3XjXhIZn1lLhkFaACTOURQXjWhV4BA/RnOv8xvgqtqpAX9IO4mRQxSx1Rlo4tqzeqb0sOlruaOy3dug==",
    ),
    (
        "require-from-string",
        "2.0.2",
        "Xf0nWe6RseziFMu+Ap9biiUbmplq6S9/p+7w7YXP/JBHhrUDDUhwa+vANyubuqfZWTveU//DYVGsDG7RKL/vEw==",
    ),
)

#: ``(receipt bytes, public key hex) -> (exit code, parsed --json output)``
Verifier = Callable[[bytes, str], tuple[int, dict[str, Any]]]


class CheckError(Exception):
    """The verifier could not be installed, or did not behave as required."""


def check_integrity(name: str, data: bytes, expected: str) -> None:
    """Refuse *data* unless its SHA-512 is the pinned one."""
    found = base64.b64encode(hashlib.sha512(data).digest()).decode("ascii")
    if found != expected:
        raise CheckError(f"{name}: SHA-512 {found} is not the pinned {expected}")


def _download(name: str, version: str) -> bytes:
    url = f"{_REGISTRY}/{name}/-/{name.rsplit('/', 1)[-1]}-{version}.tgz"
    try:
        with urllib.request.urlopen(url, timeout=60) as reply:  # noqa: S310 - fixed https host
            data: bytes = reply.read(_MAX_ARCHIVE_BYTES + 1)
    except OSError as exc:
        raise CheckError(f"cannot download {url}: {exc}") from exc
    if len(data) > _MAX_ARCHIVE_BYTES:
        raise CheckError(f"{url} is larger than {_MAX_ARCHIVE_BYTES} bytes")
    return data


def install(root: Path) -> Path:
    """Download, check and unpack every pin under *root*; return the verifier's folder."""
    modules = root / "node_modules"
    for name, version, expected in PINS:
        data = _download(name, version)
        check_integrity(name, data, expected)
        # An npm archive holds one top folder, ``package``.
        unpacked = root / "unpacked" / name
        unpacked.mkdir(parents=True)
        with tarfile.open(fileobj=BytesIO(data), mode="r:gz") as archive:
            archive.extractall(unpacked, filter="data")
        target = modules / name
        target.parent.mkdir(parents=True, exist_ok=True)
        (unpacked / "package").rename(target)
    return modules / VERIFIER


def node_verifier(package: Path, work: Path, node: str) -> Verifier:
    """Run the package's own command line, with an empty home and no inherited settings."""

    def run(receipt: bytes, key_hex: str) -> tuple[int, dict[str, Any]]:
        path = work / "receipt.json"
        path.write_bytes(receipt)
        try:
            done = subprocess.run(  # noqa: S603 - fixed arguments
                [node, str(package / "cli.js"), str(path), "--key", key_hex, "--json"],
                cwd=work,
                env={"PATH": os.environ.get("PATH", ""), "HOME": str(work)},
                capture_output=True,
                text=True,
                timeout=60,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise CheckError(f"the verifier did not run: {exc}") from exc
        try:
            result = json.loads(done.stdout)
        except ValueError as exc:
            raise CheckError(
                f"the verifier printed no JSON (exit {done.returncode}): "
                f"{done.stdout[-500:]}{done.stderr[-500:]}"
            ) from exc
        if not isinstance(result, dict):
            raise CheckError("the verifier's JSON output is not an object")
        return done.returncode, result

    return run


def altered_receipts(receipt: bytes) -> dict[str, bytes]:
    """Copies of *receipt*, each with one thing changed and nothing signed again."""
    original = json.loads(receipt)

    def flip(text: str) -> str:
        return text[:-1] + ("0" if text[-1] != "0" else "1")

    payload, signature, kid = (copy.deepcopy(original) for _ in range(3))
    payload["payload"]["bundle_sha256"] = flip(payload["payload"]["bundle_sha256"])
    # The first half: the last digits of an Ed25519 signature also have a range check.
    sig = signature["signature"]["sig"]
    signature["signature"]["sig"] = flip(sig[:64]) + sig[64:]
    kid["signature"]["kid"] += "x"
    return {
        name: json.dumps(value).encode("utf-8")
        for name, value in (
            ("changed payload", payload),
            ("changed signature", signature),
            ("changed kid", kid),
        )
    }


def check_receipt(verify: Verifier, receipt: bytes, key_hex: str, other_key_hex: str) -> list[str]:
    """Lines describing what held; raises :class:`CheckError` at the first that did not."""
    code, result = verify(receipt, key_hex)
    if code != 0 or result.get("valid") is not True:
        raise CheckError(f"the receipt was not accepted: exit {code}, {json.dumps(result)}")
    lines = [f"accepted: the receipt (exit 0, outcome {result.get('outcome')})"]
    cases = {name: (altered, key_hex) for name, altered in altered_receipts(receipt).items()}
    cases["another key"] = (receipt, other_key_hex)
    for name, (candidate, key) in cases.items():
        code, result = verify(candidate, key)
        # Exit 2 is "could not decide", which is not a refusal of this receipt.
        if code != 1 or result.get("valid") is not False:
            raise CheckError(f"{name} was not refused: exit {code}, {json.dumps(result)}")
        lines.append(f"refused: {name} (exit 1, {result.get('error')})")
    return lines


def make_receipt(root: Path) -> tuple[bytes, str, str]:
    """``(receipt, signer key hex, unrelated key hex)`` for a freshly captured run."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.hazmat.primitives.serialization import (
        Encoding,
        PublicFormat,
        load_pem_public_key,
    )

    from novafabric.capture.orchestrator import CaptureOrchestrator
    from novafabric.envelopes.acta import export_evidence_bundle_receipt, verify_receipt
    from novafabric.evidence.bundle import EvidenceBundleBuilder
    from novafabric.evidence.signing import LocalSigner, generate_keypair

    def key_hex(pem: bytes) -> str:
        key = load_pem_public_key(pem)
        if not isinstance(key, Ed25519PublicKey):
            raise CheckError("the signer's key is not Ed25519")
        return key.public_bytes(Encoding.Raw, PublicFormat.Raw).hex()

    run = CaptureOrchestrator(base_dir=root / "runs").run(
        command=[sys.executable, "-c", "print('hi')"]
    )
    signer, other = (
        LocalSigner(generate_keypair(root / name)[0]) for name in ("keys", "other-keys")
    )
    bundle = EvidenceBundleBuilder(run.capsule_dir, signer, root / "bundle.zip").build()
    receipt = export_evidence_bundle_receipt(bundle, signer)
    verify_receipt(receipt, public_pem=signer.public_pem, bundle_path=bundle)
    return receipt, key_hex(signer.public_pem), key_hex(other.public_pem)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--node", default="node", help="Node 18+ executable (default: node)")
    parser.add_argument("--keep", type=Path, help="also write the accepted receipt to this file")
    args = parser.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="nova-acta-") as raw:
        root = Path(raw)
        for name in [n for n in os.environ if n.startswith("NOVAFABRIC_")]:
            del os.environ[name]
        # Never the caller's own capsules, keys or audit log.
        os.environ["HOME"] = os.environ["NOVAFABRIC_HOME"] = str(root / "home")
        for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
            os.environ[name] = str(root / "home" / name.lower())
        (root / "home").mkdir()
        (root / "verify").mkdir()
        try:
            package = install(root / "tool")
            verify = node_verifier(package, root / "verify", args.node)
            sample = (package / "samples" / "current-receipt.json").read_bytes()
            sample_key = (package / "samples" / "current-receipt-key.txt").read_text().strip()
            code, result = verify(sample, sample_key)
            if code != 0:
                raise CheckError(f"the verifier refuses its own sample: {json.dumps(result)}")
            receipt, key, other_key = make_receipt(root)
            lines = check_receipt(verify, receipt, key, other_key)
        except CheckError as exc:
            print(f"FAILED: {exc}", file=sys.stderr)
            return 1
        if args.keep:
            args.keep.write_bytes(receipt)
    print(f"{VERIFIER} {PINS[0][1]}")
    print("accepted: its own published sample (exit 0)")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

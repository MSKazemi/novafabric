from __future__ import annotations

import datetime
import os
import shutil
import stat
from pathlib import Path
from typing import Annotated, NoReturn, Optional

import typer
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
    load_pem_private_key,
    load_pem_public_key,
)
from rich.console import Console

from novafabric._bounded_read import read_regular_bytes
from novafabric._paths import EVIDENCE_KEY_NAME, nova_home
from novafabric._safe_path import atomic_write_bytes, fsync_dir, write_private_file
from novafabric.cli._markup import safe
from novafabric.cli._path_arg import non_empty_path

console = Console(emoji=False)
err_console = Console(emoji=False, stderr=True)

_SUBDIRS = ("capsules", "keys", "replays")


def init_cmd(
    home: Annotated[
        Optional[Path],
        typer.Option(
            "--home",
            parser=non_empty_path,
            metavar="PATH",
            help="Override NOVAFABRIC_HOME for this init.",
            show_default=False,
        ),
    ] = None,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help=(
                "Regenerate the keypair even if one already exists. The old pair is "
                "moved to keys/archive/<UTC>/, never deleted."
            ),
        ),
    ] = False,
) -> None:
    """Set up a local NovaFabric installation.

    Creates the NOVAFABRIC_HOME directory tree (capsules/, keys/, replays/)
    and generates a local Ed25519 key pair (mode 600) for signing Evidence
    Bundle exports. Idempotent — safe to run multiple times.

    It does not turn on capsule sealing: that is the explicit, optional
    `nova seal init` step, which it offers as a next step (ADR-0301).

    Scope: global (one-time setup).

    \b
    Examples:
      # Default setup (uses NOVAFABRIC_HOME or ~/.novafabric)
      nova init

      # Custom home directory
      nova init --home /data/novafabric

      # Re-generate keys (the old pair is archived under keys/archive/)
      nova init --force

      # Optional next step: seal new capsules with a local, self-asserted identity
      nova seal init
    """
    root: Path = home or nova_home()

    from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

    check_export_directory(root)
    for sub in _SUBDIRS:
        (root / sub).mkdir(parents=True, exist_ok=True)

    key_path = root / "keys" / EVIDENCE_KEY_NAME
    pub_path = key_path.with_suffix(".pub.pem")
    # lexists: a link to nothing is not "no key"; writing the new key refuses it.
    already_existed = os.path.lexists(key_path)

    if already_existed and not force:
        _check_keypair(key_path, pub_path)
        console.print(f"[green]Already initialized:[/green] {safe(root)}")
        console.print("[dim]Use --force to regenerate the signing keypair.[/dim]")
        _print_sealing_status(root)
        return

    archive_dir: Optional[Path] = None
    if already_existed:
        _refuse_if_sealing_uses(root, key_path)
    if already_existed or os.path.lexists(pub_path):
        # A public key left alone still verifies what its lost private half signed.
        archive_dir = _archive_keypair(root, key_path, pub_path)

    private_key = Ed25519PrivateKey.generate()
    priv_pem = private_key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    pub_pem = private_key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)

    # 0600 from the first byte, durable; exclusive (the old pair was archived
    # above), so a link or file planted at the name is refused, never written through.
    write_private_file(key_path, priv_pem, exclusive=True)
    atomic_write_bytes(pub_path, pub_pem)

    action = "Reinitialized" if already_existed else "Initialized"
    console.print(f"[green]{safe(action)}:[/green] {safe(root)}")
    console.print(f"  capsules  → {safe(root / 'capsules')}")
    console.print(f"  keys      → {safe(key_path)}")
    if archive_dir is not None:
        console.print(
            f"[yellow]⚠ The previous keypair was archived to {safe(archive_dir)}.[/yellow] "
            "Evidence Bundles signed with it verify only with the archived public key."
        )
    console.print()
    console.print("[bold]Next steps:[/bold]")
    console.print("  nova capture python my_agent.py")
    console.print("  nova serve --experimental")
    _print_sealing_status(root)


def _public_pem(key: Ed25519PublicKey) -> bytes:
    return key.public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)


def _check_keypair(key_path: Path, pub_path: Path) -> None:
    """Exit 1 unless the existing pair can sign and its public half verifies that.

    A missing public half is written again from the private one.
    """
    try:
        private_key = load_pem_private_key(read_regular_bytes(key_path), password=None)
    except TypeError:  # passphrase-encrypted: present, not damaged
        return
    except (OSError, ValueError, UnsupportedAlgorithm) as exc:
        _refuse_key(f"the signing key {key_path} cannot be read ({type(exc).__name__})")
    if not isinstance(private_key, Ed25519PrivateKey):
        _refuse_key(f"the signing key {key_path} is not an Ed25519 key, so it cannot sign")
    expected = _public_pem(private_key.public_key())
    if not os.path.lexists(pub_path):
        atomic_write_bytes(pub_path, expected)
        console.print(f"Wrote the missing public key again: {safe(pub_path)}")
        return
    try:
        public_key = load_pem_public_key(read_regular_bytes(pub_path))
    except (OSError, ValueError, UnsupportedAlgorithm) as exc:
        _refuse_key(f"the public key {pub_path} cannot be read ({type(exc).__name__})")
    if not isinstance(public_key, Ed25519PublicKey) or _public_pem(public_key) != expected:
        _refuse_key(f"the public key {pub_path} does not belong to the signing key {key_path}")


def _refuse_key(problem: str) -> NoReturn:
    err_console.print(
        f"[red]nova init:[/red] {safe(problem)}. Restore it, or run `nova init --force` to "
        "archive the pair and generate a new one.",
        soft_wrap=True,
    )
    raise typer.Exit(code=1)


def _print_sealing_status(root: Path) -> None:
    """Offer `nova seal init` — never run it (ADR-0301: sealing is an explicit choice)."""
    from novafabric.trust.novaseal.config import (  # noqa: PLC0415
        SealConfigError,
        read_seal_config,
    )

    config = root / "novaseal.yaml"
    if config.exists():
        try:
            read_seal_config(config)
        except SealConfigError as exc:
            console.print(
                f"[yellow]Capsule sealing: {safe(exc)}. New capsules will not be sealed "
                "until it is fixed.[/yellow]",
                soft_wrap=True,
            )
            return
        console.print(f"[dim]Capsule sealing: configured ({safe(config)}).[/dim]")
        return
    console.print(
        "  nova seal init                  # optional: seal new capsules with a local, "
        "self-asserted identity (offline)"
    )
    console.print(
        "[dim]Capsule sealing is off until you run `nova seal init` (or configure "
        "novaseal.yaml).[/dim]"
    )


def _refuse_if_sealing_uses(root: Path, key_path: Path) -> None:
    """Exit 1 when novaseal.yaml signs with this key: rotating it would orphan the cert."""
    from novafabric.trust.novaseal.config import (  # noqa: PLC0415
        SealConfigError,
        read_seal_config,
    )

    config = root / "novaseal.yaml"
    try:
        raw = read_seal_config(config)
    except SealConfigError as exc:
        err_console.print(
            f"[red]nova init --force:[/red] {safe(exc)}, so it cannot be told whether it signs "
            f"with {safe(key_path)}. Nothing was changed. Fix the file or move it away first."
        )
        raise typer.Exit(code=1) from None
    if not raw or not raw.get("key_path"):
        return
    try:
        if not isinstance(raw["key_path"], str):
            raise ValueError("key_path is not text")
        same = Path(raw["key_path"]).expanduser().resolve() == key_path.resolve()
    # RuntimeError: a "~user" with no home; ValueError: a NUL byte or not text.
    except (OSError, RuntimeError, ValueError):
        err_console.print(
            f"[red]nova init --force:[/red] the key_path in {safe(config)} is not a usable "
            f"path, so it cannot be told whether it signs with {safe(key_path)}. Nothing was "
            "changed. Fix the file or move it away first."
        )
        raise typer.Exit(code=1) from None
    if same:
        err_console.print(
            f"[red]nova init --force:[/red] {safe(config)} signs capsules with {safe(key_path)}. "
            "Rotating it here would leave a certificate that no longer matches the key. "
            "Rotate the sealing key with `nova seal init --force`, or point key_path at "
            "another key first."
        )
        raise typer.Exit(code=1)


def _archive_keypair(root: Path, key_path: Path, pub_path: Path) -> Path:
    """Move the current pair to keys/archive/<UTC>/ (mode 700); return that directory."""
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    archive_root = root / "keys" / "archive"
    target = archive_root / stamp
    suffix = 1
    while target.exists():
        suffix += 1
        target = archive_root / f"{stamp}-{suffix}"
    target.mkdir(parents=True)
    archive_root.chmod(stat.S_IRWXU)
    target.chmod(stat.S_IRWXU)
    for source in (key_path, pub_path):
        if os.path.lexists(source):
            shutil.move(str(source), str(target / source.name))
            fsync_dir(source.parent)
    fsync_dir(target)
    return target

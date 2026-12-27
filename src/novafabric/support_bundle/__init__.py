"""Support bundle — redacted, hash-manifested diagnostics tarball (ADR-0187).

**Experimental.** First slice of ADR-0187: :func:`build_support_bundle`
produces a ``.tar.gz`` containing ONLY allowlisted members
(:data:`ALLOWED_MEMBERS`); anything not explicitly allowlisted stays out
(D3, deny-by-default). The normative exclusions of D2 (no tokens/keys/
credentials, no capsule payloads, no prompts/responses, no PII, no
env-var values) are enforced by construction: collectors never read
those surfaces, and every structured payload passes the redaction
pipeline before serialization.

``manifest.json`` records the SHA-256 and size of every member, the
bundle schema version, the redaction ruleset version, and the creation
timestamp (D4) — the bundle is verifiable offline.

Second slice (2026-07-16): bounded log collection — ``logs/*.log``
members are the line-redacted tails of recent log files found via the
opt-in ``NOVAFABRIC_LOG_DIR`` / ``$NOVAFABRIC_HOME/logs`` convention
(:func:`collect_recent_logs`); when none exist, ``logs/README.txt``
records that honestly.

Privacy-review slice (2026-11-27): every member except ``versions.json`` is passed through the
local-identity scrub (:mod:`novafabric.support_bundle._scrub` — home directory,
user name in a path, this host's name), tar entries carry no owner name or id,
and ``MANIFEST.txt`` tells the human reading the archive what each file is, what
was never collected, and what to check before sharing it.

Handoff-review slice (2026-12-02): ``MANIFEST.txt`` also gives each file's size
and how many redaction placeholders it holds, and the archive is reproducible —
every entry and the gzip header carry the bundle's ``created_at`` time and no
file name, so the same inputs at the same time give the same bytes.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import stat
import tarfile
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO

from novafabric._safe_path import open_unshared
from novafabric.support_bundle._collect import (
    LOGS_README_MEMBER,
    collect_doctor,
    collect_env_names,
    collect_health,
    collect_recent_logs,
    collect_redacted_config,
    collect_versions,
)
from novafabric.support_bundle._redact import REDACTED, REDACTION_RULESET_VERSION
from novafabric.support_bundle._scrub import (
    HOST_PLACEHOLDER,
    LOCAL_SCRUB_VERSION,
    USER_PLACEHOLDER,
    LocalIdentity,
    scrub_text,
    scrub_value,
)

__all__ = [
    "ALLOWED_MEMBERS",
    "BUNDLE_SCHEMA_VERSION",
    "LOCAL_SCRUB_VERSION",
    "MANIFEST_TEXT_MEMBER",
    "REDACTION_RULESET_VERSION",
    "BundleNotWritten",
    "PlannedMember",
    "SupportBundleResult",
    "build_support_bundle",
    "collect_recent_logs",
]

#: Bundle schema version recorded in ``manifest.json``.
BUNDLE_SCHEMA_VERSION = "1"

#: The human-readable table of contents (what each file is and why it is there).
MANIFEST_TEXT_MEMBER = "MANIFEST.txt"

#: The static allowlist (ADR-0187 D3). A file that is not named here is
#: never added to the tarball, even if present in the staging directory.
#: The only dynamic extension is the bounded-log slice: ``logs/<file>.log``
#: member names returned by :func:`collect_recent_logs` in this build (and
#: nothing else) are additionally allowed.
ALLOWED_MEMBERS: tuple[str, ...] = (
    MANIFEST_TEXT_MEMBER,
    "doctor.json",
    "versions.json",
    "config.redacted.yaml",
    "env.txt",
    "health.json",
    LOGS_README_MEMBER,
    "manifest.json",
)

#: What the masking rules are known to leave readable, as ``MANIFEST.txt`` says it.
MASKING_LIMIT_LINES: tuple[str, ...] = (
    "A value that holds a space and is written without quotes is replaced only up",
    "to the space. After password= or secret=, a first word shorter than four",
    "characters takes the next word with it only if that word holds a digit or a",
    "sign. A value written right after its name with nothing between them",
    "(passwordX, -pX) is not recognised. After a flag (--password ab cd), a first",
    "word shorter than four characters is not replaced either. A quoted value that",
    "starts with ; and then a space, after a token or key name without quotes, is",
    "not replaced if it holds no digit and is shorter than eight characters or",
    "holds a space, a bracket, <, >, =, +, ;, a comma or a backslash, or if the",
    "line was cut off (token=\"; two words\"). After a password name, such a value",
    "without a digit that holds a bracket, <, >, =, + or a backslash is not",
    "replaced either. A line that holds",
    "an sk- key split by an apostrophe is replaced whole. Such a key is not",
    "recognised where the rest is s, t, d, m, ll, re or ve, or is fewer than",
    "eight letters right after sk- or a prefix that ends in -.",
)

#: Why each static member is in the bundle, as printed in ``MANIFEST.txt``.
#: A guard test fails if an allowlisted member has no entry here.
MEMBER_PURPOSES: dict[str, str] = {
    MANIFEST_TEXT_MEMBER: "This file: what each file is, what was left out, and what to check.",
    "doctor.json": (
        "Storage health as `nova doctor --check-storage` sees it: backend name, schema "
        "version, migration state, row counts per table, or the error that stopped the check."
    ),
    "versions.json": (
        "NovaFabric, Python and operating-system versions, and which optional extras are "
        "fully installed. Most problems start with a version or a missing extra."
    ),
    "config.redacted.yaml": (
        "The listed settings of the server config file: switches, numbers, paths and the "
        "host of each URL; the listen host and the two SAML attribute names as written. "
        "Other names and free values show as [SET] or as a count, and unlisted keys are "
        "only counted. Present only when a config can be read and parsed."
    ),
    "env.txt": (
        "The NAMES of the NOVAFABRIC_* and NOVA_* environment variables that are set. "
        "Values are never read into the bundle."
    ),
    "health.json": (
        "Whether the data directory, registry database and capsule directory exist, the "
        "registry size and the number of capsules. No capsule is opened."
    ),
    LOGS_README_MEMBER: (
        "Present when no recent log file was found, or when one was left out (unreadable, "
        "or over the size limit); says which."
    ),
    "manifest.json": (
        "SHA-256 and size of every other file plus the rule versions in force, so a "
        "recipient can check that nothing was changed after the bundle was made."
    ),
}

_LOG_PURPOSE = (
    "The redacted tail of a recent log file from NOVAFABRIC_LOG_DIR or $NOVAFABRIC_HOME/logs. "
    "Copied text: review it."
)

#: Why a static member can be missing, as printed in ``MANIFEST.txt``.
_ABSENT_REASONS: dict[str, str] = {
    "config.redacted.yaml": (
        "no server config file was found, or it could not be read or parsed, "
        "or it is too large"
    ),
    LOGS_README_MEMBER: "recent log files were found and are included under logs/",
}


@dataclass(frozen=True)
class PlannedMember:
    """One file about to be packed, as shown to the user before writing."""

    name: str
    size_bytes: int
    placeholders: dict[str, int]


class BundleNotWritten(Exception):
    """The review callback declined; no archive was written."""


#: Sees the exact files about to be packed; ``False`` stops the write.
Review = Callable[[list[PlannedMember]], bool]


@dataclass(frozen=True)
class SupportBundleResult:
    """Outcome of :func:`build_support_bundle`."""

    path: Path
    members: list[str]
    manifest_sha256: str


def build_support_bundle(
    output_path: Path,
    *,
    log_window_hours: int = 24,
    config_path: Path | None = None,
    staging_dir: Path | None = None,
    identity: LocalIdentity | None = None,
    created_at: datetime | None = None,
    review: Review | None = None,
    chosen: bool = True,
) -> SupportBundleResult:
    """Build a redacted diagnostics tarball at *output_path*.

    *chosen* is ``False`` for a default name: nothing is written through a link
    or a hard link there.


    ``log_window_hours`` bounds the ``logs/`` members (only ``*.log`` files
    modified within the window are collected, tail-truncated to a total
    byte budget and line-redacted) and is recorded in the manifest.
    ``config_path`` overrides the default server-config location.
    ``staging_dir`` is exposed for tests; only allowlisted member names
    are ever taken from it (deny-by-default). ``identity`` overrides the
    home directory, user and host names scrubbed from every member (tests);
    by default they are read from the running process. ``created_at`` fixes
    the bundle time (default: now, UTC); it is recorded in both manifests and
    stamped on every archive entry, so two builds from the same inputs at the
    same ``created_at`` are byte-identical. ``review`` is called once with the files
    about to be packed, before *output_path* is touched; if it returns ``False``,
    :class:`BundleNotWritten` is raised.
    """
    from novafabric.capsule._manifest_write import check_export_target  # noqa: PLC0415

    check_export_target(output_path)
    resolved_identity = identity or LocalIdentity.current()
    when = (created_at or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if staging_dir is not None:
        return _build_in(
            staging_dir, output_path, log_window_hours, config_path, resolved_identity, when,
            review, chosen,
        )
    with tempfile.TemporaryDirectory(prefix="nova-support-bundle-") as tmp:
        return _build_in(
            Path(tmp), output_path, log_window_hours, config_path, resolved_identity, when,
            review, chosen,
        )


def _write_text(path: Path, text: str) -> None:
    """Write a member. A name read from the system may hold bytes that are not UTF-8."""
    path.write_text(text, encoding="utf-8", errors="backslashreplace")


def _build_in(
    staging: Path,
    output_path: Path,
    log_window_hours: int,
    config_path: Path | None,
    identity: LocalIdentity,
    when: datetime,
    review: Review | None,
    chosen: bool,
) -> SupportBundleResult:
    staging.mkdir(parents=True, exist_ok=True)
    created_at = when.isoformat()
    mtime = int(when.timestamp())

    _write_json(staging / "doctor.json", scrub_value(collect_doctor(), identity))
    # Not scrubbed: versions and platform strings hold no path, and a host named
    # like a distribution or a kernel ("ubuntu", "linux") would rewrite them.
    _write_json(staging / "versions.json", collect_versions())
    _write_json(staging / "health.json", scrub_value(collect_health(), identity))
    _write_text(staging / "env.txt", scrub_text(collect_env_names(), identity))
    redacted_config = collect_redacted_config(config_path, identity=identity)
    if redacted_config is not None:
        _write_text(staging / "config.redacted.yaml", redacted_config)

    # Bounded, redacted log members (ADR-0187 follow-on slice). Only the
    # names produced by the collector in THIS build extend the allowlist —
    # a stray file in the staging dir stays out (deny-by-default). A log file
    # name can carry the host name too, so names are scrubbed like content.
    log_members = _scrub_log_members(collect_recent_logs(log_window_hours), identity)
    for name, text in log_members.items():
        member_path = staging / name
        member_path.parent.mkdir(parents=True, exist_ok=True)
        _write_text(member_path, text)
    allowed = list(ALLOWED_MEMBERS) + sorted(set(log_members) - set(ALLOWED_MEMBERS))

    # The human-readable table of contents. Written before manifest.json so
    # the manifest hashes it like any other member.
    present = [
        name
        for name in allowed
        if name not in (MANIFEST_TEXT_MEMBER, "manifest.json") and (staging / name).exists()
    ]
    details = {name: _member_details((staging / name).read_bytes()) for name in present}
    _write_text(
        staging / MANIFEST_TEXT_MEMBER,
        render_manifest_text(
            present,
            created_at=created_at,
            log_window_hours=log_window_hours,
            details=details,
        ),
    )

    # Manifest over every allowlisted member present so far (D4).
    members: dict[str, dict[str, Any]] = {}
    for name in allowed:
        member = staging / name
        if name == "manifest.json" or not member.exists():
            continue
        data = member.read_bytes()
        members[name] = {
            "sha256": hashlib.sha256(data).hexdigest(),
            "size_bytes": len(data),
        }
    manifest = {
        "bundle_schema_version": BUNDLE_SCHEMA_VERSION,
        "redaction_ruleset_version": REDACTION_RULESET_VERSION,
        "local_scrub_version": LOCAL_SCRUB_VERSION,
        "created_at": created_at,
        "log_window_hours": log_window_hours,
        "members": members,
    }
    manifest_bytes = _write_json(staging / "manifest.json", manifest)
    manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()

    if review is not None:
        planned = [
            PlannedMember(name, *_member_details((staging / name).read_bytes()))
            for name in allowed
            if (staging / name).exists()
        ]
        if not review(planned):
            raise BundleNotWritten

    # Deny-by-default assembly: only allowlisted names leave the staging dir.
    # The gzip header gets the bundle time and no file name (gzip would
    # otherwise record the output name and the wall clock), so the archive is
    # reproducible from its inputs.
    output_path.parent.mkdir(parents=True, exist_ok=True)
    included: list[str] = []

    def _entry(info: tarfile.TarInfo) -> tarfile.TarInfo:
        info = _anonymise_tarinfo(info)
        info.mtime = mtime
        return info

    with (
        _open_owner_only(output_path, chosen=chosen) as raw,
        gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=mtime) as compressed,
        tarfile.open(fileobj=compressed, mode="w", format=tarfile.PAX_FORMAT) as tar,
    ):
        for name in allowed:
            member = staging / name
            if member.exists():
                tar.add(member, arcname=name, filter=_entry)
                included.append(name)

    return SupportBundleResult(
        path=output_path,
        members=included,
        manifest_sha256=manifest_sha256,
    )


#: The placeholders the redaction and the local scrub leave behind, in the
#: order ``MANIFEST.txt`` reports them. (``~`` for the home directory is not
#: counted: it is also an ordinary character.)
_PLACEHOLDERS: tuple[str, ...] = (REDACTED, USER_PLACEHOLDER, HOST_PLACEHOLDER)


def _member_details(data: bytes) -> tuple[int, dict[str, int]]:
    """Size in bytes and placeholder counts of one member, for ``MANIFEST.txt``."""
    text = data.decode("utf-8", errors="replace")
    return len(data), {p: text.count(p) for p in _PLACEHOLDERS if p in text}


def _detail_line(size: int, counts: dict[str, int]) -> str:
    replaced = (
        "placeholders: " + ", ".join(f"{n} x {p}" for p, n in counts.items())
        if counts
        else "no placeholders"
    )
    return f"{size} bytes; {replaced}"


def render_manifest_text(
    present: list[str],
    *,
    created_at: str,
    log_window_hours: int,
    details: dict[str, tuple[int, dict[str, int]]] | None = None,
) -> str:
    """The body of ``MANIFEST.txt`` for a bundle holding *present* members.

    Plain text on purpose: the person deciding whether to share the archive
    should not need a JSON viewer to find out what is in it. *details* maps a
    member to its size and placeholder counts (:func:`_member_details`); each
    one known is printed under the member's line, so the reader can see which
    files had something replaced before opening any of them.
    """
    details = details or {}
    listed = [MANIFEST_TEXT_MEMBER, *present, "manifest.json"]
    width = max(len(name) for name in (*listed, *ALLOWED_MEMBERS)) + 2
    lines = [
        "NovaFabric support bundle - contents",
        "====================================",
        "",
        f"Created {created_at} by `nova support-bundle` (experimental).",
        "It was written to this computer only. Nothing was uploaded or sent.",
        "Review every file below before you decide to share the archive.",
        "",
        "Files in this bundle",
        "--------------------",
    ]
    for name in listed:
        purpose = MEMBER_PURPOSES.get(name, _LOG_PURPOSE)
        lines.append(f"{name.ljust(width)}{purpose}")
        if name in details:
            lines.append(f"{'':{width}}({_detail_line(*details[name])})")
    absent = [name for name in ALLOWED_MEMBERS if name not in listed and name in _ABSENT_REASONS]
    if absent:
        lines += ["", "Not in this bundle", "------------------"]
        lines += [f"{name.ljust(width)}{_ABSENT_REASONS[name]}" for name in absent]
    lines += [
        "",
        "Never collected",
        "---------------",
        "- environment-variable values (env.txt lists names only)",
        "- the serve token, issued tokens, signing keys and certificates",
        "- Run Capsule payloads, prompts and responses: no collector opens a capsule",
        "- log files that are symbolic links: only regular *.log files are read",
        "",
        "Redaction applied",
        "-----------------",
        f"- redaction ruleset {REDACTION_RULESET_VERSION}: values under secret-like keys "
        "(token, secret, password, key, dsn, credential, authorization, bearer, cookie, "
        "passphrase, passwd, pwd, pepper, salt, and names ending in _pass or basic_auth), "
        "the value after a secret command-line flag, "
        "the secret part of a Slack, Discord or Teams webhook URL, "
        "the value of an Authorization or Cookie header, "
        "Bearer and Basic credentials, JSON Web Tokens, private-key blocks (PEM and PGP), "
        "signature, token and ticket parameters in a URL query, the password of "
        "curl -u user:pass, "
        "known credential shapes and "
        "the password in a URL (scheme://user:password@host) and a token alone in an "
        "http(s) URL (https://token@host) become [REDACTED]",
        f"- local identity scrub {LOCAL_SCRUB_VERSION}: your home directory becomes ~, the "
        "user name after a home, scratch or tmp directory or in a user= field becomes "
        "[USER], and this computer's host name, as a whole word, becomes [HOSTNAME] "
        "(versions.json is left as is); archive entries carry no owner name or id",
        "",
        "Check before sharing",
        "--------------------",
        "Redaction is pattern-based. It cannot recognise every secret, and it keeps",
        "remote host names, IP addresses and database user names because they are",
        "often the diagnosis. A host name joined to other text by - or _ (for",
        "example serve-<host>.log) and a user name elsewhere in free text are kept.",
        *MASKING_LIMIT_LINES,
    ]
    if any(name.startswith("logs/") and name.endswith(".log") for name in present):
        lines += [
            f"The logs/ files are copied text from the last {log_window_hours} hour(s): they",
            "contain whatever the programs writing them logged, which can include",
            "prompts, responses or personal data. Read them, or delete them from the",
            "archive, before sharing.",
        ]
    lines += [
        "",
        "To inspect:  tar -tzvf <bundle>.tar.gz",
        "To extract:  mkdir review && tar -xzf <bundle>.tar.gz -C review",
        "",
    ]
    return "\n".join(lines)


def _scrub_log_members(members: dict[str, str], identity: LocalIdentity) -> dict[str, str]:
    """Scrub log member names and content; two names that scrub to the same
    value are kept apart with a numeric suffix rather than one overwriting the other."""
    scrubbed: dict[str, str] = {}
    for name, text in members.items():
        # A member name that is not UTF-8 cannot be listed in MANIFEST.txt.
        new_name = scrub_text(name, identity).encode("utf-8", "backslashreplace").decode("utf-8")
        if new_name in scrubbed:
            stem, dot, ext = new_name.rpartition(".")
            base, suffix = (stem, f".{ext}") if dot else (new_name, "")
            counter = 2
            while f"{base}-{counter}{suffix}" in scrubbed:
                counter += 1
            new_name = f"{base}-{counter}{suffix}"
        scrubbed[new_name] = scrub_text(text, identity)
    return scrubbed


def _open_owner_only(path: Path, *, chosen: bool = True) -> BinaryIO:
    """*path* opened for writing, readable by its owner only, whatever the umask.

    A file that is already there is made private before it is emptied and written.
    With *chosen* ``False``, for a default name, a link or hard link there is
    removed and a new file made, so what it pointed to is not written.

    Raises:
        OSError: the file cannot be opened, or its mode cannot be changed.
    """
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_BINARY", 0)
    descriptor = os.open(path, flags, 0o600) if chosen else open_unshared(path, 0o600)
    try:
        if stat.S_ISREG(os.fstat(descriptor).st_mode):
            if hasattr(os, "fchmod"):
                os.fchmod(descriptor, 0o600)
            os.ftruncate(descriptor, 0)
    except OSError:
        os.close(descriptor)
        raise
    return os.fdopen(descriptor, "wb")


def _anonymise_tarinfo(info: tarfile.TarInfo) -> tarfile.TarInfo:
    """Strip the local owner from an archive entry.

    ``tarfile.add`` records the staging file's uid, gid and — looked up from the
    password database — the owner's user and group *names*. Those names are the
    local account the bundle was cut on, which is exactly what the scrub removes
    from the content.
    """
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    info.mode = 0o644 if info.isfile() else 0o755
    return info


def _write_json(path: Path, payload: dict[str, Any]) -> bytes:
    data = json.dumps(payload, indent=2, sort_keys=True).encode("utf-8")
    path.write_bytes(data)
    return data

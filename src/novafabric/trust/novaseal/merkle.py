"""Merkle log backends for NovaSeal v0.1 — SQLite (default) and Postgres (Scale-S4).

Per ADR-003 (regulated-industries study): each capsule signing event appends
a leaf to the log's Merkle tree. The root is recomputed on each append.

Tables:
    leaves(leaf_index INTEGER PK, leaf_hash TEXT, entry_json TEXT)
    tree_heads(tree_size INTEGER PK, root_hash TEXT, root_version INTEGER NULL)
    log_meta(key TEXT PK, value TEXT)   -- holds the log's ``root_version``

Append-only invariant is enforced at the DB level by triggers: on SQLite for the
leaves, on Postgres for the leaves and the tree heads, TRUNCATE included. The owner of
the tables (or of the file) can remove them, so they stop mistakes, not the operator.

Merkle tree structure — the root is versioned (ADR-0313):
    Both versions hash leaves as H(0x00 || entry_bytes) and internal nodes as
    H(0x01 || left || right); the empty tree's root is H(b"").

    - **v2** (``ROOT_VERSION_V2``, written by every log created from
      ADR-0313 on): the RFC 6962 / RFC 9162 Merkle Tree Hash. An n-leaf tree
      splits at the largest power of two k < n; equivalently, an odd node at
      the end of a level is promoted to the next level unchanged. Nothing is
      duplicated, so the root commits to the tree size: [a, b, c] and
      [a, b, c, c] have different roots. Inclusion and consistency proofs are
      the RFC 9162 §2.1.3 / §2.1.4 audit and consistency paths.
    - **v1** (``ROOT_VERSION_V1``, every log and seal written before ADR-0313):
      an odd level is padded by duplicating its last node. The root does
      **not** commit to the tree size — [a, b, c] and [a, b, c, c] share a
      root — so a v1 root is verified only together with its ``tree_size``
      (:func:`verify_root`, :func:`verify_consistency_proof`, and the
      ``nova verify`` log check all refuse a v1 root presented without one).

    A log has exactly one root version for its whole life, recorded in
    ``log_meta`` and on every tree head; a structure that carries a root
    (log entry, checkpoint, consistency proof) carries ``root_version`` beside
    it, and an absent ``root_version`` means v1. The two versions coincide
    for power-of-two sizes (the trees are identical there).

Inclusion proof:
    A list of sibling hashes, leaf to root, needed to reconstruct the root
    from a given leaf. The verifier recomputes upward from the leaf and needs
    the tree size (v1: constant proof length per size; v2: the RFC 9162
    algorithm consumes exactly the path the size implies).

Scale-S4 — Postgres backend
    ``PostgresMerkleLog`` uses psycopg (psycopg3).  Install:
        pip install novafabric[seal-postgres]

    ``verify_consistency()`` on the Postgres backend is *partially* sampled:
    it spot-checks SAMPLE_SIZE random leaves, then verifies the current root
    against a root recomputed from **all** stored leaf hashes.  Sampling
    therefore applies only to the entry_json re-hash (entries outside the
    sample are trusted to match their stored leaf_hash, which is sound given
    the append-only guarantee enforced at the DB layer).  The root
    recomputation is never sampled — that full pass *is* the tamper
    detection for the stored leaf_hash column.

    **Full recompute is the guarantee; its cost is documented, not optimised
    away (ADR-0268, owner decision 2026-10-09).**  Recomputing the newest
    root over 1M leaves costs ~1M SHA-256 calls in Python: measured at
    1361 ms in-process with no database involved at all.  Checking the stored
    head of every earlier size as well needs O(N log N) calls, about 10
    (v2) or 19 (v1) per leaf at 1M leaves (:func:`_prefix_roots`), and is most
    of the time.  The ~1.9 s end-to-end figure of earlier releases covers the
    newest root only; the whole check took 6.2 s (v2) and 9.6 s (v1) at 1M
    entries on a 32-CPU VM with Postgres 16 (2026-12-24).  The former
    Scale-S4 criterion of p99 < 200 ms at 1M entries was never met and is
    withdrawn, not deferred.

    Reaching 200 ms would mean not recomputing the full root — verifying
    inclusion proofs for the sampled leaves against a signed tree head
    instead, as Certificate Transparency does.  That is a different and
    weaker guarantee, not a speed-up, and ADR-0268 rejects it for now.  The
    nightly ``tests/seal/test_postgres_merkle.py`` benchmark is a regression
    guard on this cost, not a latency target.

    For a full re-hash audit (slower, O(N) Python SHA-256 calls), call
    ``verify_consistency(full=True)``.

Factory:
    Use ``open_merkle_log(uri)`` to obtain the right backend automatically:
    - ``Path`` / ``str`` path → ``MerkleLog`` (SQLite)
    - ``str`` starting with ``postgresql://``, ``postgres://`` or
      ``postgresql+psycopg://`` → ``PostgresMerkleLog``
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import re
import secrets
import sqlite3
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar, Union, cast

from novafabric._sqlite_snapshot import NoWriteReader
from novafabric._sqlite_util import connect_sqlite, ensure_wal
from novafabric.trust.novaseal._quoted import quoted
from novafabric.trust.novaseal.log_location import (
    refuse_address_without_scheme,
    shown_location,
)

#: Legacy root (through v0.105): odd levels padded by duplicating the last node.
#: Does not commit to the tree size; verified only with ``tree_size`` (ADR-0313).
ROOT_VERSION_V1 = 1
#: RFC 6962 / RFC 9162 Merkle Tree Hash; commits to the tree size (ADR-0313).
ROOT_VERSION_V2 = 2
#: The version every newly created log writes.
CURRENT_ROOT_VERSION = ROOT_VERSION_V2
SUPPORTED_ROOT_VERSIONS = frozenset({ROOT_VERSION_V1, ROOT_VERSION_V2})

#: ``scheme`` of a v1 consistency proof (aligned perfect-subtree decomposition).
CONSISTENCY_SCHEME_V1 = "novafabric-padded-subtree-v1"
#: ``scheme`` of a v2 consistency proof (RFC 9162 §2.1.4 consistency path).
CONSISTENCY_SCHEME_V2 = "rfc9162-consistency"


class MerkleError(Exception):
    """Raised on Merkle log integrity violations."""


class MerkleSizeRequiredError(MerkleError):
    """A root or proof was presented for verification without its tree size.

    A v1 root does not commit to the tree size, so it means nothing without
    one; ADR-0313 applies the same rule to v2 so no verification path depends
    on which version it happens to be handed.
    """


class LeavesRemovedError(MerkleError):
    """An append found a tree head for a size the log has yet to reach."""


class UnreadableLeafError(MerkleError):
    """A stored leaf hash is not a SHA-256 digest, so no root or proof covers it."""


class UnreadableEntryError(MerkleError):
    """A stored entry body is not text holding a JSON object."""


class UnreadableHeadError(MerkleError):
    """A stored tree head is not text."""


class UnsupportedRootVersionError(MerkleError):
    """A ``root_version`` that this NovaFabric does not implement."""


@dataclass
class ConsistencyResult:
    """Result of a Merkle log consistency verification."""

    leaf_count: int
    root_hash: str
    consistent: bool
    errors: list[str] = field(default_factory=list)
    # Additive (ADR-0313): the root version the log was verified under.
    root_version: int = ROOT_VERSION_V1


_LEAF_HASH = re.compile(r"[0-9a-fA-F]{64}")

#: ``leaf_hash`` of a SQLite row, or '' when it is not 64 hex digits. SQLite stores any type
#: and any bytes in the column, and reading text that is not UTF-8 raises.
_SQLITE_LEAF_HASH = (
    "CASE WHEN typeof(leaf_hash) = 'text' AND length(leaf_hash) = 64"
    " AND leaf_hash NOT GLOB '*[^0-9a-fA-F]*' THEN leaf_hash ELSE '' END"
)


#: The bytes of a SQLite text column, or NULL when the row holds something else there.
_SQLITE_ENTRY_JSON = "CASE WHEN typeof(entry_json) = 'text' THEN CAST(entry_json AS BLOB) END"
_SQLITE_ROOT_HASH = "CASE WHEN typeof(root_hash) = 'text' THEN CAST(root_hash AS BLOB) END"


def _stored_text(value: object) -> str | None:
    """The text of a stored entry body or tree head, or None when it is not UTF-8 text."""
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError:
            return None
    return value if isinstance(value, str) else None


def _entry_body(value: object, leaf_index: int) -> dict[str, object]:
    """The parsed entry of a leaf.

    Raises:
        UnreadableEntryError: when the stored body is not text holding a JSON object.
    """
    text = _stored_text(value)
    if text is None:
        raise UnreadableEntryError(_unreadable_body_error(leaf_index))
    entry = next(_parsed_entries([text]))
    if entry is None:
        raise UnreadableEntryError(
            f"entry {leaf_index} has an unreadable body: it is not a JSON object"
        )
    return entry


def _parsed_entries(entry_jsons: Iterable[str | None]) -> Iterator[dict[str, Any] | None]:
    """The entry each stored body holds, or None for one that holds no JSON object.

    ``append`` stores nothing else, so None means the body was damaged or replaced.
    """
    for entry_json in entry_jsons:
        try:
            entry = None if entry_json is None else json.loads(entry_json)
        except (ValueError, RecursionError):
            entry = None
        yield entry if isinstance(entry, dict) else None


def _head_hash(value: object) -> str:
    """The root of a stored tree head.

    Raises:
        UnreadableHeadError: when it is not text.
    """
    text = _stored_text(value)
    if text is None:
        raise UnreadableHeadError(
            "a tree head has an unreadable hash (not text). Run `nova seal log verify`."
        )
    return text


def _unreadable_body_error(leaf_index: int) -> str:
    return f"entry {leaf_index} has an unreadable body: it is not text"


def _unreadable_head_errors(heads: Mapping[int, str | None]) -> list[str]:
    return [
        f"the tree head of size {size} has an unreadable hash: it is not text"
        for size, root in sorted(heads.items())
        if root is None
    ]


def _is_leaf_hash(value: object) -> bool:
    return isinstance(value, str) and _LEAF_HASH.fullmatch(value) is not None


def _all_readable(leaf_hashes: list[str]) -> bool:
    """:func:`_is_leaf_hash` of every one, without a Python call for each (a log can be long)."""
    try:
        return all(map(_LEAF_HASH.fullmatch, leaf_hashes))
    except TypeError:  # not text
        return False


def _readable(leaf_hashes: list[str]) -> list[str]:
    """*leaf_hashes* as given.

    Raises:
        UnreadableLeafError: when one of them is not a SHA-256 digest.
    """
    if _all_readable(leaf_hashes):
        return leaf_hashes
    for position, value in enumerate(leaf_hashes):
        if not _is_leaf_hash(value):
            raise UnreadableLeafError(
                f"the entry at position {position} has an unreadable hash (not 64 hex "
                "digits). Run `nova seal log verify`."
            )
    return leaf_hashes


def _unreadable_leaf_errors(unreadable: list[tuple[int, int]]) -> list[str]:
    """Errors for the ``(position, leaf_index)`` of every unreadable leaf hash."""
    if not unreadable:
        return []
    return [
        *(
            f"entry {index} has an unreadable hash: it is not 64 hex digits"
            for _, index in unreadable
        ),
        f"no tree head from size {unreadable[0][0] + 1} on could be checked: each covers "
        "an entry that cannot be read",
    ]


def _removed_leaf_errors(largest_head: int | None, leaf_count: int) -> list[str]:
    """An error when a stored tree head covers more leaves than the log holds.

    The head at the remaining size still matches after trailing leaves are deleted,
    so this is the only sign left in the log. It does not survive the heads being
    deleted too: that needs a root recorded outside the log (``--old-root``).
    """
    if largest_head is None or largest_head <= leaf_count:
        return []
    return [
        f"a stored tree head covers {largest_head} leaves but the log holds "
        f"{leaf_count}: leaves were removed"
    ]


def _earlier_head_errors(
    heads: Mapping[int, str | None], leaf_hashes: list[str], root_version: int
) -> list[str]:
    """Errors for the stored heads of sizes below the current one.

    Every append stores the head of its size in the same transaction, so a head
    that is absent or differs was removed, or the leaves below it changed. The one
    other source is the unlocked Postgres append of v0.107.0 and earlier (see
    ``_PG_RACE_NOTE``). Comparing only the newest head misses a rewrite that also
    replaced that one. A head that is None could not be read: see
    :func:`_unreadable_head_errors`.
    """
    missing: list[int] = []
    wrong: list[int] = []
    roots = _prefix_roots(leaf_hashes[:-1], root_version)
    for size, root in enumerate(roots, start=1):
        if size not in heads:
            missing.append(size)
        elif heads[size] not in (None, root):
            wrong.append(size)
    errors: list[str] = []
    if missing:
        errors.append(
            f"no tree_head found for size {missing[0]} "
            f"({len(missing)} earlier size(s) have none)"
        )
    if wrong:
        errors.append(
            f"root mismatch at size {wrong[0]}: the stored head is not the root of the "
            f"first {wrong[0]} leaves ({len(wrong)} earlier head(s) differ)"
        )
    return errors


def root_version_of(record: Mapping[str, Any]) -> int:
    """Return the ``root_version`` a record declares — absent (or null) means v1.

    Raises:
        UnsupportedRootVersionError: for a value that is not a supported version.
    """
    value = record.get("root_version")
    if value is None:
        return ROOT_VERSION_V1
    return _check_root_version(value)


def _check_root_version(value: object) -> int:
    supported = isinstance(value, int) and not isinstance(value, bool)
    if not supported or value not in SUPPORTED_ROOT_VERSIONS:
        raise UnsupportedRootVersionError(
            f"unsupported root_version {quoted(value)} (supported: "
            f"{sorted(SUPPORTED_ROOT_VERSIONS)}, ADR-0313)"
        )
    return value


def _is_size(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


# ---------------------------------------------------------------------------
# Hash primitives
# ---------------------------------------------------------------------------

def _leaf_hash(entry_bytes: bytes) -> str:
    return hashlib.sha256(b"\x00" + entry_bytes).hexdigest()


def _node_hash(left: str, right: str) -> str:
    left_b = bytes.fromhex(left)
    right_b = bytes.fromhex(right)
    return hashlib.sha256(b"\x01" + left_b + right_b).hexdigest()


def _empty_hash() -> str:
    return hashlib.sha256(b"").hexdigest()


# ---------------------------------------------------------------------------
# Merkle root computation
# ---------------------------------------------------------------------------

def _compute_root(leaf_hashes: list[str]) -> str:
    """Compute the **v1** Merkle root (odd level padded by duplicating its last node).

    Kept so that every log and seal written before ADR-0313 keeps verifying. The v1
    root does **not** commit to the tree size — ``[a, b, c]`` and ``[a, b, c, c]``
    have the same root — so it must only ever be compared together with its
    ``tree_size``. New code should call :func:`compute_root` with an explicit version.
    """
    if not leaf_hashes:
        return _empty_hash()
    nodes = list(leaf_hashes)
    while len(nodes) > 1:
        if len(nodes) % 2 == 1:
            nodes.append(nodes[-1])  # pad with duplicate
        nodes = [_node_hash(nodes[i], nodes[i + 1]) for i in range(0, len(nodes), 2)]
    return nodes[0]


def _next_level_v2(nodes: list[str]) -> list[str]:
    """One RFC 6962 level up: pair left to right, promote a trailing odd node unchanged."""
    parents = [_node_hash(nodes[i], nodes[i + 1]) for i in range(0, len(nodes) - 1, 2)]
    if len(nodes) % 2 == 1:
        parents.append(nodes[-1])
    return parents


def _compute_root_v2(leaf_hashes: list[str]) -> str:
    """The **v2** root: RFC 6962 MTH — split at the largest power of two, no duplication.

    Computed level by level with odd-node promotion, which is the same tree as the
    recursive RFC 6962 §2.1 definition. Commits to the tree size.
    """
    if not leaf_hashes:
        return _empty_hash()
    nodes = list(leaf_hashes)
    while len(nodes) > 1:
        nodes = _next_level_v2(nodes)
    return nodes[0]


def compute_root(leaf_hashes: list[str], *, root_version: int) -> str:
    """Compute the Merkle root of *leaf_hashes* under an explicit *root_version*."""
    if _check_root_version(root_version) == ROOT_VERSION_V2:
        return _compute_root_v2(leaf_hashes)
    return _compute_root(leaf_hashes)


def verify_root(
    leaf_hashes: list[str],
    root_hash: str,
    *,
    tree_size: int | None,
    root_version: int | None,
) -> bool:
    """Check that *leaf_hashes* are exactly a tree of *tree_size* leaves with *root_hash*.

    Both the size and the root are compared, for both versions (ADR-0313).
    *root_version* ``None`` means v1, as for a record without the field.

    Raises:
        MerkleSizeRequiredError: when *tree_size* is ``None`` — a root is never
            verified without its size.
        UnsupportedRootVersionError: for an unknown *root_version*.
    """
    if tree_size is None:
        raise MerkleSizeRequiredError(
            "a Merkle root is verified only together with its tree_size (ADR-0313)"
        )
    version = ROOT_VERSION_V1 if root_version is None else _check_root_version(root_version)
    if not _is_size(tree_size) or tree_size != len(leaf_hashes):
        return False
    return compute_root(leaf_hashes, root_version=version) == root_hash


def merkle_layers(
    leaf_hashes: list[str], *, root_version: int = ROOT_VERSION_V1
) -> list[list[str]]:
    """Return every layer of the Merkle tree, leaves first and the root last.

    Read-only companion to :func:`compute_root` for visualization (ADR-0172). It applies
    the pairing rule of *root_version* — v1 (the default, as for a document without a
    ``root_version``) duplicates the last node of an odd layer before pairing; v2 promotes
    it to the next layer unchanged — so ``merkle_layers(x, root_version=v)[-1] ==
    [compute_root(x, root_version=v)]`` always holds. The first layer is the leaves exactly
    as given (never padded); each subsequent layer is the level above it, as stored (a v1
    layer never shows its padding duplicate). The input list is not mutated. This touches
    no signing or verification path — it only re-derives the hashes the root computation
    discards.
    """
    if not leaf_hashes:
        raise MerkleError("Empty tree has no layers")
    version = _check_root_version(root_version)
    layers: list[list[str]] = [list(leaf_hashes)]
    nodes = list(leaf_hashes)
    while len(nodes) > 1:
        if version == ROOT_VERSION_V2:
            nodes = _next_level_v2(nodes)
        else:
            if len(nodes) % 2 == 1:
                nodes = [*nodes, nodes[-1]]  # pad with duplicate (new list; never mutate a layer)
            nodes = [_node_hash(nodes[i], nodes[i + 1]) for i in range(0, len(nodes), 2)]
        layers.append(list(nodes))
    return layers


def _prefix_roots(leaf_hashes: list[str], root_version: int) -> Iterator[str]:
    """Yield the root of the first 1, 2, … n leaves, in O(n log n) hashes in total.

    Holds the roots of the perfect subtrees tiling the leaves seen so far, and
    folds them for each size under *root_version*'s padding rule (the rule of
    :func:`_fold_subtrees`, here on raw digests: this runs about 10 (v2) or 19 (v1)
    hashes per leaf at 1M leaves, and hex conversion took over a third of the time).

    The count cannot be lowered. The nodes on the right edge of the tree of size k
    belong to no other size, so checking every stored head needs all of them.
    """
    pad = _check_root_version(root_version) == ROOT_VERSION_V1
    sha256 = hashlib.sha256
    stack: list[tuple[int, bytes]] = []
    for size, leaf in enumerate(leaf_hashes, start=1):
        height, digest = 0, bytes.fromhex(leaf)
        while stack and stack[-1][0] == height:
            digest = sha256(b"\x01" + stack.pop()[1] + digest).digest()
            height += 1
        stack.append((height, digest))
        for target_height, left in stack[-2::-1]:
            while pad and height < target_height:
                digest = sha256(b"\x01" + digest + digest).digest()
                height += 1
            digest = sha256(b"\x01" + left + digest).digest()
            height += 1
        # One leaf is its own root, as the log stores it.
        yield leaf if size == 1 else digest.hex()


def _fold_subtrees(stack: list[tuple[int, str]], version: int) -> str:
    """Fold subtree roots (strictly decreasing height, not empty) into the tree root.

    v2 (RFC 6962) joins them as they are. v1 first raises the right-hand
    accumulator to its left neighbour's height with ``H(r, r)`` duplication.
    """
    height, current = stack[-1]
    for target_height, left in reversed(stack[:-1]):
        while version == ROOT_VERSION_V1 and height < target_height:
            current = _node_hash(current, current)
            height += 1
        current = _node_hash(left, current)
        height += 1
    return current


# ---------------------------------------------------------------------------
# One tree for many checks
# ---------------------------------------------------------------------------

class MerkleTrees:
    """The last tree built from each log, for the many capsules of one bulk run.

    It saves hashing, not reading: a check still reads every leaf hash and the stored head
    from the log, and a tree serves only while the leaves just read are, one by one, the
    ones it was built from. A log that was edited, cut off, replaced or appended to since
    gets a new tree. Make one per run and drop it: it holds about two hashes per entry.
    """

    def __init__(self) -> None:
        self._kept: dict[Path, tuple[int, list[list[str]]]] = {}

    def __len__(self) -> int:
        return len(self._kept)

    def kept(self, log: Path, leaf_hashes: list[str]) -> list[list[str]] | None:
        """The layers built from exactly *leaf_hashes*, under either root version."""
        _, layers = self._kept.get(log, (0, [[]]))
        return layers if layers[0] and layers[0] == leaf_hashes else None

    def layers(self, log: Path, leaf_hashes: list[str], root_version: int) -> list[list[str]]:
        """The layers of *leaf_hashes* under *root_version*, built when they are not kept."""
        layers = self.kept(log, leaf_hashes)
        if layers is None or self._kept[log][0] != root_version:
            layers = merkle_layers(_readable(leaf_hashes), root_version=root_version)
            self._kept[log] = (root_version, layers)
        return layers


def _path_in_layers(leaf_index: int, layers: list[list[str]], root_version: int) -> list[str]:
    """:func:`_compute_inclusion_proof`, read from the tree's :func:`merkle_layers`."""
    proof = []
    for height, nodes in enumerate(layers[:-1]):
        own = leaf_index >> height
        if own ^ 1 < len(nodes):
            proof.append(nodes[own ^ 1])
        elif root_version == ROOT_VERSION_V1:
            proof.append(nodes[own])  # the padding duplicate
    return proof


def _root_in_layers(size: int, layers: list[list[str]], root_version: int) -> str:
    """:func:`compute_root` of the first *size* leaves, read from a tree of at least as many.

    Only full subtrees are taken from the layers: those hold no padding, so they are the
    same in both root versions. The rest is folded under *root_version*.
    """
    version = _check_root_version(root_version)
    if size == 0:
        return _empty_hash()
    stack: list[tuple[int, str]] = []
    start = 0
    for height in range(size.bit_length() - 1, -1, -1):
        if size >> height & 1:
            stack.append((height, layers[height][start >> height]))
            start += 1 << height
    return _fold_subtrees(stack, version)


# ---------------------------------------------------------------------------
# Inclusion proof
# ---------------------------------------------------------------------------

def _compute_inclusion_proof(
    leaf_index: int, leaf_hashes: list[str], root_version: int = ROOT_VERSION_V1
) -> list[str]:
    """Return sibling hashes (leaf to root) needed to prove leaf_index is in the tree.

    v1 (the default, for pre-ADR-0313 callers): one sibling per level, the padded
    duplicate included. v2: the RFC 9162 §2.1.3.1 audit path — a level where the
    node is promoted unchanged contributes no sibling.
    """
    if not leaf_hashes:
        raise MerkleError("Empty tree has no inclusion proof")
    if leaf_index < 0 or leaf_index >= len(leaf_hashes):
        raise MerkleError(
            f"leaf_index {leaf_index} out of range (tree size {len(leaf_hashes)})"
        )
    version = _check_root_version(root_version)

    nodes = list(leaf_hashes)
    idx = leaf_index
    proof = []

    while len(nodes) > 1:
        if version == ROOT_VERSION_V2:
            sibling = idx ^ 1
            if sibling < len(nodes):  # else: the lone trailing node, promoted as is
                proof.append(nodes[sibling])
            nodes = _next_level_v2(nodes)
        else:
            if len(nodes) % 2 == 1:
                nodes.append(nodes[-1])
            sibling = idx ^ 1  # XOR with 1 flips the last bit: left↔right
            proof.append(nodes[sibling])
            nodes = [_node_hash(nodes[i], nodes[i + 1]) for i in range(0, len(nodes), 2)]
        idx //= 2

    return proof


def _verify_inclusion_v2(
    leaf_hash: str, leaf_index: int, proof: list[str], expected_root: str, tree_size: int
) -> bool:
    """RFC 9162 §2.1.3.2 inclusion verification (consumes exactly the path *tree_size* implies)."""
    fn = leaf_index
    sn = tree_size - 1
    current = leaf_hash
    for sibling in proof:
        if sn == 0:
            return False  # path longer than the tree of this size allows
        if fn & 1 or fn == sn:
            current = _node_hash(sibling, current)
            if not fn & 1:
                while not fn & 1 and fn != 0:
                    fn >>= 1
                    sn >>= 1
        else:
            current = _node_hash(current, sibling)
        fn >>= 1
        sn >>= 1
    return sn == 0 and current == expected_root


def verify_inclusion_proof(
    leaf_hash: str,
    leaf_index: int,
    proof: list[str],
    expected_root: str,
    tree_size: int,
    *,
    root_version: int = ROOT_VERSION_V1,
) -> bool:
    """Recompute the root from *proof* and compare it to *expected_root* at *tree_size*.

    *root_version* defaults to v1 — the meaning of a record with no ``root_version``.

    Rejects out-of-range leaf indices: because v1 odd levels are padded by
    duplicating the last leaf, a v1 proof for an index >= tree_size could
    otherwise recompute to the real root (a phantom-inclusion soundness gap).
    A v1 proof cannot tell ``tree_size`` n from n + 1 when leaf n duplicates
    leaf n - 1; only the log can (see ``nova verify``'s local-log check). A v2
    proof is checked with the RFC 9162 algorithm, which binds it to *tree_size*.
    """
    version = _check_root_version(root_version)
    if not _is_size(tree_size) or tree_size <= 0 or leaf_index < 0 or leaf_index >= tree_size:
        return False
    if version == ROOT_VERSION_V2:
        return _verify_inclusion_v2(leaf_hash, leaf_index, proof, expected_root, tree_size)

    idx = leaf_index
    current = leaf_hash

    for sibling in proof:
        if idx % 2 == 0:
            current = _node_hash(current, sibling)
        else:
            current = _node_hash(sibling, current)
        idx //= 2

    return current == expected_root


def inclusion_proof_length(tree_size: int) -> int:
    """Number of sibling hashes in a **v1** inclusion proof for a tree of *tree_size* leaves.

    Under the v1 duplicate-padding construction every level halves (rounding up) until
    one node remains, so every leaf's proof has exactly this many entries. A carried
    v1 proof of any other length is malformed. (A v2 path length depends on the leaf
    index; :func:`verify_inclusion_proof` enforces it for v2.)
    """
    if tree_size <= 0:
        raise MerkleError("tree_size must be positive")
    depth = 0
    nodes = tree_size
    while nodes > 1:
        nodes = (nodes + 1) // 2
        depth += 1
    return depth


# ---------------------------------------------------------------------------
# Consistency proof (ADR-0041 v0.2, gap-001; versioned by ADR-0313)
#
# v1: the tree pads odd levels by duplicating the last node, which differs
# from RFC 6962 §2.1 unbalanced trees — so RFC 6962 consistency proofs do not
# apply verbatim (for non-power-of-two sizes the old root is not a node of
# the new tree).  The v1 proof is therefore an *aligned perfect-subtree
# decomposition* proof, valid against this duplicate-padding tree shape:
#
#   proof = decomposition of leaves[0:old_size] into maximal aligned perfect
#           subtrees (their root hashes), plus the decomposition of
#           leaves[old_size:new_size].
#
# The verifier recomputes BOTH roots from those O(log n + log m) hashes using
# the same padding rule; because the old-prefix commitment appears in both
# computations, matching roots prove the new log extends the old one
# append-only.  ADR-0313 adds the check that the subtree heights are exactly
# the decomposition the claimed old_size / new_size imply — without it, a v1
# proof said nothing about the sizes it connected.
#
# v2: the RFC 9162 §2.1.4 consistency path (``scheme`` CONSISTENCY_SCHEME_V2),
# wire-compatible in content with RFC 6962 / RFC 9162 consistency proofs.
# ---------------------------------------------------------------------------


def _perfect_root(leaf_hashes: list[str]) -> str:
    """Root of a perfect (power-of-two) subtree — pure pairing, no padding."""
    nodes = list(leaf_hashes)
    while len(nodes) > 1:
        nodes = [_node_hash(nodes[i], nodes[i + 1]) for i in range(0, len(nodes), 2)]
    return nodes[0]


def _aligned_blocks(start: int, end: int) -> list[tuple[int, int]]:
    """``(offset, size)`` of the maximal aligned perfect subtrees covering [start, end)."""
    blocks: list[tuple[int, int]] = []
    i = start
    while i < end:
        size = 1
        while i % (size * 2) == 0 and i + size * 2 <= end:
            size *= 2
        blocks.append((i, size))
        i += size
    return blocks


def _decompose_range(
    leaf_hashes: list[str], start: int, end: int
) -> list[dict[str, Any]]:
    """Decompose leaves[start:end] into maximal aligned perfect subtrees.

    Each part is ``{"height": h, "hash": root}`` for a subtree of 2**h leaves
    whose global start index is a multiple of its size.
    """
    return [
        {"height": size.bit_length() - 1, "hash": _perfect_root(leaf_hashes[i : i + size])}
        for i, size in _aligned_blocks(start, end)
    ]


def _root_from_parts(parts: list[dict[str, Any]]) -> str:
    """Recompute the v1 duplicate-padding tree root from aligned subtree parts.

    First merges adjacent equal-height parts bottom-up (binary-counter
    stack), then folds right-to-left raising the right accumulator with
    ``H(r, r)`` duplication — exactly what :func:`_compute_root` does to a
    trailing partial subtree.
    """
    if not parts:
        return _empty_hash()
    stack: list[tuple[int, str]] = []
    for part in parts:
        height, digest = int(part["height"]), str(part["hash"])
        stack.append((height, digest))
        while len(stack) >= 2 and stack[-1][0] == stack[-2][0]:
            h_right, right = stack.pop()
            _h_left, left = stack.pop()
            stack.append((h_right + 1, _node_hash(left, right)))
    return _fold_subtrees(stack, ROOT_VERSION_V1)


def _verify_consistency_v1(
    proof: Mapping[str, Any], old_root: str, new_root: str, old_size: int, new_size: int
) -> bool:
    if proof.get("scheme", CONSISTENCY_SCHEME_V1) != CONSISTENCY_SCHEME_V1:
        return False
    old_parts = list(proof.get("old_parts", []))
    tail_parts = list(proof.get("tail_parts", []))
    if not old_parts:
        return False
    # ADR-0313: the parts must be exactly the decomposition the claimed sizes imply.
    expected_old = [size.bit_length() - 1 for _i, size in _aligned_blocks(0, old_size)]
    expected_tail = [size.bit_length() - 1 for _i, size in _aligned_blocks(old_size, new_size)]
    if [int(p["height"]) for p in old_parts] != expected_old:
        return False
    if [int(p["height"]) for p in tail_parts] != expected_tail:
        return False
    if _root_from_parts(old_parts) != old_root:
        return False
    return _root_from_parts(old_parts + tail_parts) == new_root


def _largest_power_of_two_below(n: int) -> int:
    """Largest power of two strictly less than *n* (n >= 2) — the RFC 6962 split point."""
    k = 1
    while k * 2 < n:
        k *= 2
    return k


def _subproof_v2(m: int, leaves: list[str], complete: bool) -> list[str]:
    """RFC 6962 §2.1.2 SUBPROOF(m, D[n], b)."""
    n = len(leaves)
    if m == n:
        return [] if complete else [_compute_root_v2(leaves)]
    k = _largest_power_of_two_below(n)
    if m <= k:
        return [*_subproof_v2(m, leaves[:k], complete), _compute_root_v2(leaves[k:])]
    return [*_subproof_v2(m - k, leaves[k:], False), _compute_root_v2(leaves[:k])]


def _verify_consistency_v2(
    old_size: int, new_size: int, path: list[str], old_root: str, new_root: str
) -> bool:
    """RFC 9162 §2.1.4.2 consistency verification."""
    if old_size == new_size:
        return not path and old_root == new_root
    if not path:
        return False
    if old_size & (old_size - 1) == 0:  # an exact power of two: the old root is a node
        path = [old_root, *path]
    fn = old_size - 1
    sn = new_size - 1
    while fn & 1:
        fn >>= 1
        sn >>= 1
    first = second = path[0]
    for node in path[1:]:
        if sn == 0:
            return False
        if fn & 1 or fn == sn:
            first = _node_hash(node, first)
            second = _node_hash(node, second)
            if not fn & 1:
                while not fn & 1 and fn != 0:
                    fn >>= 1
                    sn >>= 1
        else:
            second = _node_hash(second, node)
        fn >>= 1
        sn >>= 1
    return sn == 0 and first == old_root and second == new_root


def verify_consistency_proof(
    proof: Mapping[str, Any],
    old_root: str,
    new_root: str,
    *,
    old_size: int | None = None,
    new_size: int | None = None,
) -> bool:
    """Offline check that the log at *new_size* extends the log at *old_size*.

    *proof* is the dict produced by ``MerkleLog.consistency_proof()`` /
    ``PostgresMerkleLog.consistency_proof()``; its ``root_version`` (absent: v1)
    selects the algorithm. Pure function — no log access.

    ADR-0313: the sizes are required. Each root is compared together with the
    size it belongs to: the proof's own ``old_size`` / ``new_size`` must equal the
    caller's, and the proof's structure must be the one those sizes imply.

    Raises:
        MerkleSizeRequiredError: when *old_size* or *new_size* is not given.
    """
    if old_size is None or new_size is None:
        raise MerkleSizeRequiredError(
            "a consistency proof is verified only against the old_size and new_size "
            "whose roots it connects (ADR-0313)"
        )
    if not _is_size(old_size) or not _is_size(new_size) or not 1 <= old_size <= new_size:
        return False
    for key, expected in (("old_size", old_size), ("new_size", new_size)):
        if key in proof and proof[key] != expected:
            return False
    try:
        version = root_version_of(proof)
    except UnsupportedRootVersionError:
        return False
    try:
        if version == ROOT_VERSION_V1:
            return _verify_consistency_v1(proof, old_root, new_root, old_size, new_size)
        path = proof.get("path")
        if proof.get("scheme") != CONSISTENCY_SCHEME_V2 or not isinstance(path, list):
            return False
        if not all(isinstance(h, str) for h in path):
            return False
        return _verify_consistency_v2(old_size, new_size, path, old_root, new_root)
    except (KeyError, TypeError, ValueError):  # malformed part or non-hex hash
        return False


def _build_consistency_proof(
    leaf_hashes: list[str],
    old_size: int,
    new_size: int,
    root_version: int = ROOT_VERSION_V1,
) -> dict[str, Any]:
    """Shared proof builder over an in-memory leaf-hash list."""
    if old_size <= 0:
        raise MerkleError("old_size must be >= 1")
    if old_size > new_size:
        raise MerkleError(
            f"old_size {old_size} exceeds new_size {new_size}"
        )
    if new_size > len(leaf_hashes):
        raise MerkleError(
            f"new_size {new_size} exceeds tree size {len(leaf_hashes)}"
        )
    version = _check_root_version(root_version)
    _readable(leaf_hashes[:new_size])
    if version == ROOT_VERSION_V2:
        return {
            "scheme": CONSISTENCY_SCHEME_V2,
            "root_version": ROOT_VERSION_V2,
            "old_size": old_size,
            "new_size": new_size,
            "path": _subproof_v2(old_size, leaf_hashes[:new_size], True),
            "old_root": _compute_root_v2(leaf_hashes[:old_size]),
            "new_root": _compute_root_v2(leaf_hashes[:new_size]),
        }
    return {
        "scheme": CONSISTENCY_SCHEME_V1,
        "root_version": ROOT_VERSION_V1,
        "old_size": old_size,
        "new_size": new_size,
        "old_parts": _decompose_range(leaf_hashes, 0, old_size),
        "tail_parts": _decompose_range(leaf_hashes, old_size, new_size),
        "old_root": _root_from_parts(_decompose_range(leaf_hashes, 0, old_size)),
        "new_root": _compute_root(leaf_hashes[:new_size]),
    }


# ---------------------------------------------------------------------------
# MerkleLog — SQLite-backed, append-only
# ---------------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS leaves (
    leaf_index  INTEGER PRIMARY KEY,
    leaf_hash   TEXT    NOT NULL,
    entry_json  TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS tree_heads (
    tree_size   INTEGER PRIMARY KEY,
    root_hash   TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS log_meta (
    key         TEXT    PRIMARY KEY,
    value       TEXT    NOT NULL
);

CREATE TRIGGER IF NOT EXISTS reject_leaf_delete
BEFORE DELETE ON leaves
BEGIN
    SELECT RAISE(FAIL, 'leaves is append-only; DELETE is forbidden');
END;

CREATE TRIGGER IF NOT EXISTS reject_leaf_update
BEFORE UPDATE ON leaves
BEGIN
    SELECT RAISE(FAIL, 'leaves is append-only; UPDATE is forbidden');
END;
"""

_ROOT_VERSION_KEY = "root_version"

_KEYID_RE = re.compile(r"[0-9a-f]{64}")


def _is_keyid(value: object) -> bool:
    """A seal entry ``keyid``: the lowercase SHA-256 hex of the signer certificate."""
    return isinstance(value, str) and _KEYID_RE.fullmatch(value) is not None


def _keyid_pattern(keyid: str) -> str:
    """LIKE pattern for the canonical ``"keyid":"<hex>"`` member of a seal entry.

    Only called with a validated hex digest, so the pattern holds no wildcard.
    """
    return f'%"keyid":"{keyid}"%'


#: An unreadable entry may be the one asked for, so no lookup answers "not in the log" over
#: one: a removed seal would then read as a capsule that was never sealed.
_CANNOT_LOOK_UP = (
    "an entry of the Merkle log cannot be read, so it cannot be told that the log does "
    "not hold this one. Run `nova seal log verify`."
)


def _entries_where(
    entry_jsons: Iterable[str | None], member: str, value: str
) -> list[dict[str, Any]]:
    """Every parsed entry whose *member* equals the non-empty string *value* exactly.

    Raises:
        UnreadableEntryError: none matched, and an entry could not be read.
    """
    if not isinstance(value, str) or not value:
        return []
    found: list[dict[str, Any]] = []
    unreadable = False
    for entry in _parsed_entries(entry_jsons):
        if entry is None:
            unreadable = True
        elif entry.get(member) == value:
            found.append(entry)
    if unreadable and not found:
        raise UnreadableEntryError(_CANNOT_LOOK_UP)
    return found


@dataclass(frozen=True)
class RunIndex:
    """The entries under each non-empty string ``run_id``, from one read of a log."""

    by_run: Mapping[str, list[dict[str, Any]]]
    #: Whether an entry could not be read, so that a run missing here may be in the log.
    unreadable: bool = False

    def run_entries(self, run_id: str) -> list[dict[str, Any]]:
        """The entries of *run_id*.

        Raises:
            UnreadableEntryError: there is none, and an entry could not be read.
        """
        found = self.by_run.get(run_id, [])
        if self.unreadable and not found:
            raise UnreadableEntryError(_CANNOT_LOOK_UP)
        return found

    def names_a_run(self) -> bool:
        """Whether an entry carries a ``run_id``.

        Raises:
            UnreadableEntryError: none does, and an entry could not be read.
        """
        if self.unreadable and not self.by_run:
            raise UnreadableEntryError(_CANNOT_LOOK_UP)
        return bool(self.by_run)


def _group_by_run(entry_jsons: Iterable[str | None]) -> RunIndex:
    by_run: dict[str, list[dict[str, Any]]] = {}
    unreadable = False
    for entry in _parsed_entries(entry_jsons):
        if entry is None:
            unreadable = True
        elif isinstance(run_id := entry.get("run_id"), str) and run_id:
            by_run.setdefault(run_id, []).append(entry)
    return RunIndex(by_run, unreadable)


def _any_entry_has(entry_jsons: Iterable[str | None], member: str, value: str) -> bool:
    """True when a parsed entry's *member* equals the non-empty string *value*.

    A generator passed here stops at the first match.

    Raises:
        UnreadableEntryError: none matched, and an entry could not be read.
    """
    if not isinstance(value, str) or not value:
        return False
    unreadable = False
    for entry in _parsed_entries(entry_jsons):
        if entry is None:
            unreadable = True
        elif entry.get(member) == value:
            return True
    if unreadable:
        raise UnreadableEntryError(_CANNOT_LOOK_UP)
    return False


def _resolve_log_root_version(
    recorded: str | None, has_leaves: bool, requested: int | None, where: str
) -> int:
    """The root version of a log: recorded, else v1 for a legacy non-empty log, else new.

    A log written before ADR-0313 has no recorded version but has leaves — its
    tree heads are v1 roots, so it stays v1 for its whole life (switching would
    leave heads of two versions in one log, and no consistency proof spans them).
    """
    if recorded is not None:
        try:
            version = _check_root_version(int(recorded))
        except ValueError as exc:
            raise UnsupportedRootVersionError(
                f"{where}: unreadable root_version {recorded!r}"
            ) from exc
    elif has_leaves:
        version = ROOT_VERSION_V1
    else:
        version = CURRENT_ROOT_VERSION if requested is None else _check_root_version(requested)
    if requested is not None and requested != version:
        raise MerkleError(
            f"{where} records root_version {version}; it cannot be opened as "
            f"root_version {requested} (a log keeps one root version, ADR-0313)"
        )
    return version


_Read = TypeVar("_Read", bound=Callable[..., Any])


def _one_state(method: _Read) -> _Read:
    """Run a :class:`MerkleLog` read against one committed state of a read-only log."""

    @functools.wraps(method)
    def read(self: MerkleLog, *args: Any, **kwargs: Any) -> Any:
        reader = self._reader
        if reader is None:
            return method(self, *args, **kwargs)

        def attempt(connection: sqlite3.Connection) -> Any:
            self._conn = connection
            return method(self, *args, **kwargs)

        try:
            return reader.read(attempt)
        except OSError as exc:
            raise MerkleError(
                f"the Merkle log at {shown_location(self._db_path)} cannot be read: {exc}"
            ) from exc

    return cast("_Read", read)


def _refuse_inside_capsule(db_path: Path) -> None:
    """A log is never written inside a capsule: it would change the evidence.

    Raises:
        MerkleLocationError: *db_path* lies in a capsule, sealed or not.
    """
    from novafabric.capsule._manifest_write import capsule_containing  # noqa: PLC0415
    from novafabric.trust.novaseal.log_location import MerkleLocationError  # noqa: PLC0415

    capsule = capsule_containing(db_path)
    if capsule is not None:
        raise MerkleLocationError(
            f"merkle_db {shown_location(db_path)} is inside the capsule {capsule}; "
            "writing the log there "
            "would change the capsule, and break its seal. Nothing was written. Set "
            "merkle_db to a path outside every capsule."
        )


class MerkleLog:
    """Append-only Merkle log backed by SQLite.

    Thread-safety: SQLite in WAL mode is used; callers that share the same
    :class:`MerkleLog` instance must hold an external lock for concurrent
    appends. Single-threaded use (one ``nova capture`` at a time) is safe.

    Root version (ADR-0313): a new, empty log writes v2 roots; a log created
    before ADR-0313 (leaves present, no recorded version) stays v1. Pass
    *root_version* only to require a version — a mismatch with the recorded
    one raises :class:`MerkleError`.
    """

    def __init__(
        self, db_path: Path, *, root_version: int | None = None, read_only: bool = False
    ) -> None:
        # Expand ``~`` here, at the one place that creates the file: before
        # audit L28 ``MerkleLog(Path("~/x.db"))`` made a literal ``./~``
        # directory in the current working directory.
        db_path = Path(db_path).expanduser()
        self._db_path = db_path
        #: Set for a read-only log; the read methods go through it (:func:`_one_state`).
        self._reader: NoWriteReader | None = None
        #: The leaf hashes last read, and the connection they are the leaves of.
        self._leaves: tuple[sqlite3.Connection, list[str]] | None = None
        #: Set by a bulk run, so its checks of one log share a tree.
        self.trees: MerkleTrees | None = None
        if read_only:
            self._open_read_only(db_path, root_version)
            return
        _refuse_inside_capsule(db_path)
        refuse_address_without_scheme(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = connect_sqlite(str(db_path), check_same_thread=False)
        # Two captures may open a new log at the same moment. An unconditional
        # ``PRAGMA journal_mode=WAL`` returns SQLITE_BUSY to the loser (the busy
        # timeout does not apply to it), and the check-then-ALTER below raced
        # into "duplicate column name". Both are tolerated now.
        ensure_wal(self._conn, what="NovaSeal Merkle log")
        self._conn.executescript(_SCHEMA)
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            columns = {row[1] for row in self._conn.execute("PRAGMA table_info(tree_heads)")}
            if "root_version" not in columns:
                # Additive migration of a pre-ADR-0313 log: NULL means a v1 head.
                self._conn.execute("ALTER TABLE tree_heads ADD COLUMN root_version INTEGER")
        self._root_version = self._init_root_version(root_version)

    def _open_read_only(self, db_path: Path, requested: int | None) -> None:
        """Open an existing log for verification: no file, schema or migration is written.

        SQLite refuses every write on the connection, so a legacy log is read as it
        is — never migrated — and a missing file raises instead of being created
        (ADR-0297 S2).

        Side files (review r8): the log is in WAL mode, and any connection to such a
        file, ``mode=ro`` included, creates or writes ``-wal``/``-shm`` beside it. An
        idle log (no ``-wal``) is therefore read in place with ``immutable=1``, and a
        log with a ``-wal`` from a private in-memory copy. Each read method sees one
        committed state while another process appends; see
        :mod:`novafabric._sqlite_snapshot`.

        Raises:
            FileNotFoundError: *db_path* is not an existing regular file.
            MerkleError: the file is a database but not a NovaSeal Merkle log.
            sqlite3.DatabaseError: the file is not a SQLite database.

        A file that cannot be read, or a log that keeps changing until the copy
        deadline, raises :class:`MerkleError`.
        """
        if not db_path.is_file():
            raise FileNotFoundError(f"no NovaSeal Merkle log at {shown_location(db_path)}")

        def check(connection: sqlite3.Connection) -> int:
            tables = {
                row[0]
                for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            if not {"leaves", "tree_heads"} <= tables:
                raise MerkleError(
                    f"{shown_location(db_path)} is not a NovaSeal Merkle log (no leaves table)"
                )
            recorded = None
            if "log_meta" in tables:
                row = connection.execute(
                    "SELECT value FROM log_meta WHERE key = ?", (_ROOT_VERSION_KEY,)
                ).fetchone()
                recorded = None if row is None else str(row[0])
            has_leaves = connection.execute("SELECT 1 FROM leaves LIMIT 1").fetchone()
            return _resolve_log_root_version(
                recorded, has_leaves is not None, requested, shown_location(db_path)
            )

        try:
            self._reader = reader = NoWriteReader(db_path)
            try:
                self._root_version = reader.read(check)
            except BaseException:
                reader.close()
                raise
        except OSError as exc:
            raise MerkleError(
                f"the Merkle log at {shown_location(db_path)} cannot be read: {exc}"
            ) from exc
        self._conn = reader.connection

    def _heads_of_other_versions(self, version: int) -> int:
        """Stored tree heads whose root version is not *version* (NULL = v1)."""
        columns = {row[1] for row in self._conn.execute("PRAGMA table_info(tree_heads)")}
        if "root_version" not in columns:
            # A pre-ADR-0313 log opened read-only (never migrated): every head is v1.
            if version == ROOT_VERSION_V1:
                return 0
            row = self._conn.execute("SELECT COUNT(*) FROM tree_heads").fetchone()
        else:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM tree_heads WHERE COALESCE(root_version, 1) != ?",
                (version,),
            ).fetchone()
        return 0 if row is None else int(row[0])

    @_one_state
    def has_entry_for_capsule_id(self, capsule_id: str) -> bool:
        """True when a stored seal entry's ``capsule_id`` equals *capsule_id* exactly.

        Compared as a parsed JSON value, never as a SQL pattern: a ``LIKE`` over
        ``entry_json`` let ``%``, ``_%`` or a signer's ``keyid`` match (attack A4,
        2026-10-23).

        Raises:
            UnreadableEntryError: none matches, and an entry cannot be read. So do
                the other lookups by a member of the entry.
        """
        return _any_entry_has(self._entry_jsons(), "capsule_id", capsule_id)

    @_one_state
    def has_entry_for_run_id(self, run_id: str) -> bool:
        """True when a stored seal entry's ``run_id`` equals *run_id* exactly.

        Entries written before ``run_id`` was recorded match no run.
        """
        return _any_entry_has(self._entry_jsons(), "run_id", run_id)

    @_one_state
    def run_entries(self, run_id: str) -> list[dict[str, Any]]:
        """Every stored seal entry whose ``run_id`` equals *run_id* exactly."""
        return _entries_where(self._entry_jsons(), "run_id", run_id)

    @_one_state
    def run_index(self) -> RunIndex:
        """:meth:`run_entries` of every run the log names, from one read."""
        return _group_by_run(self._entry_jsons())

    def names_a_run(self) -> bool:
        """True when a stored seal entry carries a ``run_id``."""
        return self.run_index().names_a_run()

    def _entry_jsons(self) -> Iterator[str | None]:
        """Every entry body; None for one that is not text."""
        for (stored,) in self._conn.execute(
            f"SELECT {_SQLITE_ENTRY_JSON} FROM leaves"  # noqa: S608
        ):
            # _stored_text, without a call for each row of a large log.
            try:
                yield None if stored is None else stored.decode()
            except UnicodeDecodeError:
                yield None

    def _init_root_version(self, requested: int | None) -> int:
        with self._conn:
            row = self._conn.execute(
                "SELECT value FROM log_meta WHERE key = ?", (_ROOT_VERSION_KEY,)
            ).fetchone()
            if row is None:
                has_leaves = self._conn.execute("SELECT 1 FROM leaves LIMIT 1").fetchone()
                version = _resolve_log_root_version(
                    None, has_leaves is not None, requested, shown_location(self._db_path)
                )
                self._conn.execute(
                    "INSERT OR IGNORE INTO log_meta (key, value) VALUES (?, ?)",
                    (_ROOT_VERSION_KEY, str(version)),
                )
                row = self._conn.execute(
                    "SELECT value FROM log_meta WHERE key = ?", (_ROOT_VERSION_KEY,)
                ).fetchone()
        return _resolve_log_root_version(
            str(row[0]), True, requested, shown_location(self._db_path)
        )

    @property
    def root_version(self) -> int:
        """The root version every tree head of this log is computed under (ADR-0313)."""
        return self._root_version

    def close(self) -> None:
        if self._reader is not None:
            self._reader.close()
        else:
            self._conn.close()

    def _all_leaf_hashes(self) -> list[str]:
        """Every leaf hash; not to be changed by the caller.

        Read once per connection of a read-only log that keeps one state: the reader
        opens another when the log changed, and :func:`_one_state` then asks again.
        """
        if self._leaves is not None and self._leaves[0] is self._conn:
            return self._leaves[1]
        leaves = [
            r[0]
            for r in self._conn.execute(
                f"SELECT {_SQLITE_LEAF_HASH} FROM leaves ORDER BY leaf_index"  # noqa: S608
            ).fetchall()
        ]
        if self._reader is not None and self._reader.keeps_one_state:
            self._leaves = (self._conn, leaves)
        return leaves

    # ------------------------------------------------------------------
    # Append
    # ------------------------------------------------------------------

    def append(self, entry: dict[str, object]) -> dict[str, object]:
        """Append an entry to the log and return the log entry dict.

        The returned dict contains:
            leaf_index:      int
            leaf_hash:       str  (hex)
            root_hash:       str  (hex)
            tree_size:       int
            root_version:    int  (ADR-0313; the version root_hash is computed under)
            entry:           dict (the original entry)
            inclusion_proof: list[str] (audit path of leaf_index to root_hash)

        Raises:
            MerkleError: on DB integrity errors.
        """
        entry_bytes = json.dumps(entry, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
        leaf_hash = _leaf_hash(entry_bytes)
        entry_json = entry_bytes.decode("utf-8")
        version = self._root_version

        try:
            with self._conn:
                # BEGIN IMMEDIATE takes the write lock *before* reading the next
                # index. Under the default deferred transaction two processes
                # could both read MAX + 1 and the second INSERT failed with a
                # UNIQUE violation, leaving its capsule unsealed (measured: 10 of
                # 200 appends, 8 processes). The busy timeout queues the waiters.
                self._conn.execute("BEGIN IMMEDIATE")
                row = self._conn.execute(
                    "SELECT COALESCE(MAX(leaf_index) + 1, 0) FROM leaves"
                ).fetchone()
                leaf_index: int = row[0]

                self._conn.execute(
                    "INSERT INTO leaves (leaf_index, leaf_hash, entry_json) VALUES (?, ?, ?)",
                    (leaf_index, leaf_hash, entry_json),
                )

                # Recompute root
                all_hashes = _readable(self._all_leaf_hashes())
                root_hash = compute_root(all_hashes, root_version=version)
                tree_size = len(all_hashes)

                self._conn.execute(
                    "INSERT OR REPLACE INTO tree_heads (tree_size, root_hash, root_version)"
                    " VALUES (?, ?, ?)",
                    (tree_size, root_hash, version),
                )
                inclusion_proof = _compute_inclusion_proof(leaf_index, all_hashes, version)
        except sqlite3.Error as exc:
            # The documented contract: database faults are MerkleError, which the
            # seal path handles; a raw sqlite3 error escaped it.
            raise MerkleError(f"Merkle log append failed: {type(exc).__name__}: {exc}") from exc

        return {
            "leaf_index": leaf_index,
            "leaf_hash": leaf_hash,
            "root_hash": root_hash,
            "tree_size": tree_size,
            # Additive (ADR-0313): absent in seals written before it, meaning v1.
            "root_version": version,
            "entry": dict(entry),
            # Additive (v0.103): the audit path to root_hash at tree_size, so a
            # verifier without this log can still check inclusion offline.
            "inclusion_proof": inclusion_proof,
        }

    # ------------------------------------------------------------------
    # Read / proof
    # ------------------------------------------------------------------

    @_one_state
    def current_root(self) -> str | None:
        """Return the current Merkle root hash, or None if the log is empty."""
        row = self._conn.execute(
            f"SELECT {_SQLITE_ROOT_HASH} FROM tree_heads"  # noqa: S608
            " ORDER BY tree_size DESC LIMIT 1"
        ).fetchone()
        return _head_hash(row[0]) if row else None

    @_one_state
    def tree_size(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) FROM leaves").fetchone()
        return int(row[0])

    @_one_state
    def get_leaf(self, leaf_index: int) -> dict[str, object] | None:
        """Return the stored log entry dict for *leaf_index*, or None."""
        row = self._conn.execute(
            f"SELECT {_SQLITE_ENTRY_JSON} FROM leaves WHERE leaf_index = ?",  # noqa: S608
            (leaf_index,),
        ).fetchone()
        return None if row is None else _entry_body(row[0], leaf_index)

    @_one_state
    def get_leaf_hash(self, leaf_index: int) -> str:
        """Return the stored leaf_hash for *leaf_index* (same contract as the Postgres log)."""
        row = self._conn.execute(
            f"SELECT {_SQLITE_LEAF_HASH} FROM leaves WHERE leaf_index = ?",  # noqa: S608
            (leaf_index,),
        ).fetchone()
        if row is None:
            raise MerkleError(f"leaf_index {leaf_index} not found")
        if not _is_leaf_hash(row[0]):
            raise UnreadableLeafError(f"entry {leaf_index} has an unreadable hash")
        return str(row[0])

    @_one_state
    def find_leaf_index(self, leaf_hash: str) -> int | None:
        """Return the lowest leaf_index whose leaf_hash is *leaf_hash*, or None.

        A leaf hash can occur more than once: sealing an identical manifest
        twice with the same key appends a byte-identical leaf. To ask whether
        a *specific* position holds a leaf, compare :meth:`get_leaf_hash` at
        that index — never compare this lowest match with a recorded index.
        """
        row = self._conn.execute(
            "SELECT MIN(leaf_index) FROM leaves WHERE leaf_hash = ?", (leaf_hash,)
        ).fetchone()
        return None if row is None or row[0] is None else int(row[0])

    @_one_state
    def has_entries_for_keyid(self, keyid: str) -> bool:
        """True when the log holds a seal entry whose ``keyid`` is *keyid*.

        Seal entries are canonical JSON (``capsule_id``, ``has_tsr``, ``keyid`` and
        optional members; sorted keys, no whitespace), so the ``"keyid":"<hex>"``
        member is matched exactly. *keyid* must be a SHA-256 hex digest (a certificate
        fingerprint); anything else returns False rather than reaching SQL as a
        pattern.
        """
        if not _is_keyid(keyid):
            return False
        row = self._conn.execute(
            "SELECT 1 FROM leaves WHERE entry_json LIKE ? LIMIT 1",
            (_keyid_pattern(keyid),),
        ).fetchone()
        return row is not None or _any_entry_has(self._entry_jsons(), "keyid", keyid)

    @_one_state
    def get_inclusion_proof(self, leaf_index: int) -> list[str]:
        """Return the inclusion proof (list of sibling hashes) for *leaf_index*.

        The proof is to the current root, under this log's root version.
        """
        return _compute_inclusion_proof(
            leaf_index, _readable(self._all_leaf_hashes()), self._root_version
        )

    @_one_state
    def verify_entry(self, leaf_index: int) -> bool:
        """Verify that the stored entry at *leaf_index* is consistent with the root."""
        all_hashes = self._all_leaf_hashes()
        if leaf_index < 0 or leaf_index >= len(all_hashes):
            return False

        root = self.current_root()
        if root is None:
            return False

        version = self._root_version
        if self.trees is None:
            proof = _compute_inclusion_proof(leaf_index, _readable(all_hashes), version)
        else:
            layers = self.trees.layers(self._db_path, all_hashes, version)
            proof = _path_in_layers(leaf_index, layers, version)
        leaf_hash = all_hashes[leaf_index]
        return verify_inclusion_proof(
            leaf_hash, leaf_index, proof, root, len(all_hashes), root_version=version
        )

    @_one_state
    def compute_root_at_size(
        self, tree_size: int, *, root_version: int | None = None
    ) -> str | None:
        """Recompute the root of the first *tree_size* stored leaves (ADR-0313).

        Unlike :meth:`root_at_size` this trusts no stored head: it re-derives the
        root from the leaf hashes, under *root_version* (default: this log's).
        Returns None when the log holds fewer than *tree_size* leaves.
        """
        version = self._root_version if root_version is None else root_version
        all_hashes = self._all_leaf_hashes()
        if not _is_size(tree_size) or tree_size > len(all_hashes):
            return None
        if self.trees is not None:
            layers = self.trees.kept(self._db_path, all_hashes)
            if layers is not None:
                return _root_in_layers(tree_size, layers, version)
        return compute_root(_readable(all_hashes[:tree_size]), root_version=version)

    @_one_state
    def consistency_proof(
        self, old_size: int, new_size: int | None = None
    ) -> dict[str, Any]:
        """Build a consistency proof from *old_size* to *new_size* (ADR-0041 v0.2).

        Verifiable offline with :func:`verify_consistency_proof` (which needs both
        sizes); the proof's ``root_version`` is this log's (ADR-0313). See the
        module-level note on the v1 deviation from RFC 6962 §2.1.
        """
        all_hashes = self._all_leaf_hashes()
        return _build_consistency_proof(
            all_hashes,
            old_size,
            new_size if new_size is not None else len(all_hashes),
            self._root_version,
        )

    @_one_state
    def root_at_size(self, tree_size: int) -> str | None:
        """Stored tree head at *tree_size*, if recorded."""
        row = self._conn.execute(
            f"SELECT {_SQLITE_ROOT_HASH} FROM tree_heads WHERE tree_size = ?",  # noqa: S608
            (tree_size,),
        ).fetchone()
        return _head_hash(row[0]) if row else None

    @_one_state
    def verify_consistency(self) -> ConsistencyResult:
        """Recompute all leaf hashes and roots; compare against every stored tree head.

        Returns a :class:`ConsistencyResult` describing whether the log is
        internally consistent. An empty log is always consistent. The root is
        recomputed under the log's root version, and every stored head must
        carry that version (ADR-0313).
        """
        errors: list[str] = []
        version = self._root_version

        rows = self._conn.execute(
            f"SELECT leaf_index, {_SQLITE_LEAF_HASH}, {_SQLITE_ENTRY_JSON}"  # noqa: S608
            " FROM leaves ORDER BY leaf_index"
        ).fetchall()

        unreadable: list[tuple[int, int]] = []
        for position, row in enumerate(rows):
            entry_json = _stored_text(row[2])
            if entry_json is None:
                errors.append(_unreadable_body_error(row[0]))
            if not _is_leaf_hash(row[1]):
                unreadable.append((position, row[0]))
                continue
            if entry_json is None:
                continue
            expected = _leaf_hash(entry_json.encode("utf-8"))
            if expected != row[1]:
                errors.append(
                    f"leaf {row[0]}: stored={row[1][:16]}… "
                    f"expected={expected[:16]}…"
                )

        errors.extend(_unreadable_leaf_errors(unreadable))
        leaf_hashes = [row[1] for row in rows]
        if unreadable:  # only the heads of the sizes below the first one can be checked
            leaf_hashes = leaf_hashes[: unreadable[0][0] + 1]
        computed_root = "" if unreadable else compute_root(leaf_hashes, root_version=version)

        heads = {
            size: _stored_text(root)
            for size, root in self._conn.execute(
                f"SELECT tree_size, {_SQLITE_ROOT_HASH} FROM tree_heads"  # noqa: S608
            )
        }
        errors.extend(_unreadable_head_errors(heads))
        errors.extend(_earlier_head_errors(heads, leaf_hashes, version))

        stored_head = heads.get(len(rows))
        if len(rows) not in heads and len(rows) > 0:
            errors.append(f"no tree_head found for size {len(rows)}")
        elif stored_head is not None and not unreadable and stored_head != computed_root:
            errors.append(
                f"root mismatch at size {len(rows)}: "
                f"stored={stored_head[:16]}… "
                f"computed={computed_root[:16]}…"
            )

        top = self._conn.execute("SELECT MAX(tree_size) FROM tree_heads").fetchone()[0]
        errors.extend(_removed_leaf_errors(top, len(rows)))

        mixed = self._heads_of_other_versions(version)
        if mixed > 0:
            errors.append(
                f"{mixed} tree head(s) carry a root_version other than this log's "
                f"(v{version}) — written by a NovaFabric release that predates ADR-0313?"
            )

        return ConsistencyResult(
            leaf_count=len(rows),
            root_hash=computed_root,
            consistent=len(errors) == 0,
            errors=errors,
            root_version=version,
        )


# ---------------------------------------------------------------------------
# PostgresMerkleLog — Postgres-backed, append-only (Scale-S4)
# ---------------------------------------------------------------------------

#: Key of the transaction-scoped advisory lock that serialises Postgres Merkle appends.
_PG_APPEND_LOCK_KEY = 0x4E4F5641_5345414C  # "NOVASEAL"
#: Serialises the schema bootstrap (see ``_ensure_connected``).
_PG_SCHEMA_LOCK_KEY = 0x4E4F5641_53454348  # "NOVASECH"

_PG_SCHEMA = """
CREATE SEQUENCE IF NOT EXISTS nova_seal_leaf_seq START 0 MINVALUE 0;

CREATE TABLE IF NOT EXISTS nova_seal_leaves (
    leaf_index  BIGINT PRIMARY KEY DEFAULT nextval('nova_seal_leaf_seq'),
    leaf_hash   TEXT   NOT NULL,
    entry_json  TEXT   NOT NULL
);

CREATE TABLE IF NOT EXISTS nova_seal_tree_heads (
    tree_size  BIGINT PRIMARY KEY,
    root_hash  TEXT   NOT NULL
);

-- ADR-0313, additive: NULL means a v1 head (written before the column existed).
ALTER TABLE nova_seal_tree_heads ADD COLUMN IF NOT EXISTS root_version SMALLINT;

CREATE TABLE IF NOT EXISTS nova_seal_log_meta (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);

CREATE OR REPLACE FUNCTION _nova_seal_reject_leaf_mutate()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'nova_seal_leaves is append-only; % is forbidden', TG_OP;
END;
$$;

DROP TRIGGER IF EXISTS reject_leaf_delete ON nova_seal_leaves;
CREATE TRIGGER reject_leaf_delete
    BEFORE DELETE ON nova_seal_leaves
    FOR EACH ROW EXECUTE FUNCTION _nova_seal_reject_leaf_mutate();

DROP TRIGGER IF EXISTS reject_leaf_update ON nova_seal_leaves;
CREATE TRIGGER reject_leaf_update
    BEFORE UPDATE ON nova_seal_leaves
    FOR EACH ROW EXECUTE FUNCTION _nova_seal_reject_leaf_mutate();
"""

_PG_GUARD_FUNCTION = """
CREATE OR REPLACE FUNCTION _nova_seal_reject_change()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% is append-only; % is forbidden', TG_TABLE_NAME, TG_OP;
END;
$$
"""

#: Guards added after ``_PG_SCHEMA``: trigger name -> (table, event, level). A new log gets
#: them when it is created, an existing one the next time it is opened. CREATE TRIGGER
#: rewrites nothing and does not block readers.
_PG_GUARDS = {
    "reject_leaf_truncate": ("nova_seal_leaves", "TRUNCATE", "STATEMENT"),
    "reject_tree_head_update": ("nova_seal_tree_heads", "UPDATE", "ROW"),
    "reject_tree_head_delete": ("nova_seal_tree_heads", "DELETE", "ROW"),
    "reject_tree_head_truncate": ("nova_seal_tree_heads", "TRUNCATE", "STATEMENT"),
}

#: insufficient_privilege, read_only_sql_transaction: this role or server cannot add them.
_PG_CANNOT_GUARD = ("42501", "25006")
_PG_UNIQUE_VIOLATION = "23505"

_log = logging.getLogger(__name__)

_SAMPLE_SIZE = 1_000  # leaves spot-checked in verify_consistency() fast path

#: Added after an earlier-head error on Postgres. It stays an error: nothing stored
#: says which release wrote a head, so tolerating it would tolerate a rewrite.
_PG_RACE_NOTE = (
    "concurrent appends by NovaFabric v0.107.0 or earlier could also leave earlier "
    "heads missing or different; the log alone cannot tell that from a rewrite"
)


def _one_at_a_time(method: _Read) -> _Read:
    """Hold the log's lock for a method that ends transactions on its one connection.

    A read from another thread between the rollback and the ``transaction()`` of an
    append makes that block a savepoint, and the read's own rollback then discards
    the appended leaf.
    """

    @functools.wraps(method)
    def locked(self: PostgresMerkleLog, *args: Any, **kwargs: Any) -> Any:
        with self._lock:
            return method(self, *args, **kwargs)

    return cast(_Read, locked)


class PostgresMerkleLog:
    """Postgres-backed append-only Merkle log for NovaSeal (Scale-S4).

    Uses psycopg (psycopg3).  Connection is established lazily on first use.
    Install: ``pip install novafabric[seal-postgres]``

    ``verify_consistency()`` samples the entry_json re-hash but always recomputes
    the root of every size from the stored leaf hashes, so it is O(N log N) even on
    the fast path.  That cost is the guarantee (ADR-0268); the former
    Scale-S4 target of p99 < 200 ms is **withdrawn** —
    see the module docstring.  Pass ``full=True`` to additionally re-hash every
    entry_json.

    Root version (ADR-0313): as for :class:`MerkleLog` — a new, empty log writes
    v2; a log created before ADR-0313 stays v1; *root_version* only requires one.
    """

    def __init__(self, dsn: str, *, root_version: int | None = None) -> None:
        self._dsn = dsn
        self._conn: Any = None  # psycopg.Connection, opened lazily
        self._lock = threading.Lock()  # see _one_at_a_time
        self._requested_root_version = (
            None if root_version is None else _check_root_version(root_version)
        )
        self._resolved_root_version: int | None = None

    # ------------------------------------------------------------------
    # Internal connection management
    # ------------------------------------------------------------------

    def _ensure_connected(self) -> None:
        if self._conn is not None:
            return
        try:
            import psycopg
        except ImportError as exc:
            raise ImportError(
                "psycopg is required for PostgresMerkleLog. "
                "Install: pip install novafabric[seal-postgres]"
            ) from exc
        from novafabric._dsn import connect_bounds  # noqa: PLC0415

        try:
            self._conn = psycopg.connect(
                self._dsn, autocommit=False, **connect_bounds(self._dsn)
            )
        except Exception as exc:  # noqa: BLE001 — any failure is reported, scrubbed
            from novafabric.storage._postgres import connect_failure  # noqa: PLC0415
            from novafabric.trust.novaseal.log_location import (  # noqa: PLC0415
                MerkleLogUnreachableError,
            )

            # ``from None``: libpq quotes the part of the DSN it cannot parse.
            raise MerkleLogUnreachableError(
                f"the seal log cannot be reached: {connect_failure(psycopg, self._dsn, exc)}"
            ) from None
        self._bootstrap_schema()

    def _schema_current(self, cur: Any) -> bool:
        """True when every object ``_PG_SCHEMA`` creates is already there."""
        cur.execute(
            "SELECT to_regclass('nova_seal_leaves') IS NOT NULL"
            " AND to_regclass('nova_seal_tree_heads') IS NOT NULL"
            " AND to_regclass('nova_seal_log_meta') IS NOT NULL"
            " AND to_regclass('nova_seal_leaf_seq') IS NOT NULL"
            " AND EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid ="
            "   to_regclass('nova_seal_tree_heads') AND attname = 'root_version'"
            "   AND NOT attisdropped)"
            " AND (SELECT COUNT(*) FROM pg_trigger WHERE tgrelid ="
            "   to_regclass('nova_seal_leaves')"
            "   AND tgname IN ('reject_leaf_delete', 'reject_leaf_update')) = 2"
        )
        row = cur.fetchone()
        return bool(row and row[0])

    def _bootstrap_schema(self) -> None:
        """Create the schema if (and only if) it is not complete.

        ``_PG_SCHEMA`` is idempotent but not lock-free: ``ALTER TABLE … ADD COLUMN IF NOT
        EXISTS`` and ``DROP TRIGGER`` take ACCESS EXCLUSIVE locks even when nothing changes.
        Every new connection ran it, so a sealer connecting while another appended deadlocked
        with it (each holds a lock the other's next statement needs). Now an existing,
        complete schema is detected with a catalogue read and left alone; creation is
        serialised by a transaction-scoped advisory lock, re-checked once it is held.
        """
        with self._conn.cursor() as cur:
            if not self._schema_current(cur):
                cur.execute("SELECT pg_advisory_xact_lock(%s)", (_PG_SCHEMA_LOCK_KEY,))
                if not self._schema_current(cur):
                    cur.execute(_PG_SCHEMA)
        self._conn.commit()
        self._add_guards()

    def _missing_guards(self, cur: Any) -> list[str]:
        cur.execute(
            "SELECT tgname FROM pg_trigger WHERE tgrelid IN"
            " (to_regclass('nova_seal_leaves'), to_regclass('nova_seal_tree_heads'))"
        )
        present = {row[0] for row in cur.fetchall()}
        return [name for name in _PG_GUARDS if name not in present]

    def _add_guards(self) -> None:
        """Create the ``_PG_GUARDS`` this log does not have yet.

        A role that may append or read but does not own the tables, or a standby, cannot.
        The log worked for it before the guards existed, so it goes on, with a warning.
        """
        try:
            with self._conn.cursor() as cur:
                if self._missing_guards(cur):
                    cur.execute("SELECT pg_advisory_xact_lock(%s)", (_PG_SCHEMA_LOCK_KEY,))
                    missing = self._missing_guards(cur)
                    if missing:
                        cur.execute(_PG_GUARD_FUNCTION)
                    for name in missing:
                        table, event, level = _PG_GUARDS[name]
                        cur.execute(
                            f"CREATE TRIGGER {name} BEFORE {event} ON {table}"
                            f" FOR EACH {level} EXECUTE FUNCTION _nova_seal_reject_change()"
                        )
        except Exception as exc:
            self._conn.rollback()
            if getattr(exc, "sqlstate", None) not in _PG_CANNOT_GUARD:
                raise
            _log.warning(
                "the Postgres seal log does not refuse TRUNCATE or changes to its tree heads: "
                "this connection may not add the triggers. Open the log once as the owner "
                "of its tables, for example with `nova seal log verify`."
            )
            return
        self._conn.commit()

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                # A failed close loses nothing that was already committed.
                pass
            self._conn = None

    @property
    def root_version(self) -> int:
        """The root version every tree head of this log is computed under (ADR-0313)."""
        if self._resolved_root_version is not None:
            return self._resolved_root_version
        self._ensure_connected()
        select = "SELECT value FROM nova_seal_log_meta WHERE key = %s"
        with self._conn.cursor() as cur:
            cur.execute(select, (_ROOT_VERSION_KEY,))
            row = cur.fetchone()
            if row is None:
                cur.execute("SELECT COUNT(*) FROM nova_seal_leaves")
                count_row = cur.fetchone()
                has_leaves = bool(count_row and int(count_row[0]) > 0)
                version = _resolve_log_root_version(
                    None, has_leaves, self._requested_root_version, "Postgres Merkle log"
                )
                cur.execute(
                    "INSERT INTO nova_seal_log_meta (key, value) VALUES (%s, %s)"
                    " ON CONFLICT (key) DO NOTHING",
                    (_ROOT_VERSION_KEY, str(version)),
                )
                cur.execute(select, (_ROOT_VERSION_KEY,))
                row = cur.fetchone() or (str(version),)
        self._conn.commit()  # never leave an implicit transaction open
        self._resolved_root_version = _resolve_log_root_version(
            str(row[0]), True, self._requested_root_version, "Postgres Merkle log"
        )
        return self._resolved_root_version

    def _all_leaf_hashes(self) -> list[str]:
        self._ensure_connected()
        with self._conn.cursor() as cur:
            cur.execute("SELECT leaf_hash FROM nova_seal_leaves ORDER BY leaf_index")
            return [row[0] for row in cur.fetchall()]

    # ------------------------------------------------------------------
    # Append
    # ------------------------------------------------------------------

    @_one_at_a_time
    def append(self, entry: dict[str, object]) -> dict[str, object]:
        """Append an entry and return the log entry dict (same shape as MerkleLog)."""
        self._ensure_connected()
        version = self.root_version
        entry_bytes = json.dumps(entry, sort_keys=True, separators=(",", ":")).encode("utf-8")
        leaf_hash = _leaf_hash(entry_bytes)
        entry_json = entry_bytes.decode("utf-8")

        # A read leaves psycopg's implicit transaction open. Inside it, transaction() is
        # only a savepoint: the leaf was returned as logged but never committed, and it
        # was gone when the connection closed. Only reads can be pending here.
        self._conn.rollback()
        with self._conn.transaction():
            with self._conn.cursor() as cur:
                # Serialise appends, and number the leaf from what is stored rather than from
                # a sequence (review trust-evidence-08). A sequence value burned by any
                # rolled-back insert left a gap, after which the newest leaves had
                # leaf_index >= COUNT(*) and failed verification forever; two concurrent
                # appends each read the other's absent row and recorded a tree_size no one
                # could verify. Under the lock the index is the next free position, dense for
                # a log written by this code; a legacy log with gaps keeps working (its next
                # index stays above every existing one, so it never collides).
                cur.execute("SELECT pg_advisory_xact_lock(%s)", (_PG_APPEND_LOCK_KEY,))
                cur.execute(
                    "SELECT GREATEST(COUNT(*), COALESCE(MAX(leaf_index) + 1, 0))"
                    " FROM nova_seal_leaves"
                )
                leaf_index: int = int(cur.fetchone()[0])
                cur.execute(
                    "INSERT INTO nova_seal_leaves (leaf_index, leaf_hash, entry_json)"
                    " VALUES (%s, %s, %s)",
                    (leaf_index, leaf_hash, entry_json),
                )

                # Recompute root using all stored leaf hashes
                cur.execute(
                    "SELECT leaf_hash FROM nova_seal_leaves ORDER BY leaf_index"
                )
                all_hashes = _readable([row[0] for row in cur.fetchall()])
                root_hash = compute_root(all_hashes, root_version=version)
                tree_size = len(all_hashes)

                # No ON CONFLICT: a head already stored for this size means that leaves were
                # removed. Overwriting it destroyed the evidence; the append fails instead.
                try:
                    cur.execute(
                        "INSERT INTO nova_seal_tree_heads (tree_size, root_hash, root_version)"
                        " VALUES (%s, %s, %s)",
                        (tree_size, root_hash, version),
                    )
                except Exception as exc:
                    if getattr(exc, "sqlstate", None) != _PG_UNIQUE_VIOLATION:
                        raise
                    raise LeavesRemovedError(
                        f"leaves were removed from the Postgres seal log: it holds "
                        f"{tree_size - 1}, but a tree head for {tree_size} is already stored. "
                        "Nothing was appended. Run `nova seal log verify`."
                    ) from exc

        result: dict[str, object] = {
            "leaf_index": leaf_index,
            "leaf_hash": leaf_hash,
            "root_hash": root_hash,
            "tree_size": tree_size,
            "root_version": version,  # additive (ADR-0313)
            "entry": dict(entry),
        }
        # A legacy log written with a sequence can have gaps, in which case the leaf's
        # position differs from leaf_index and a proof would not verify against it —
        # carry the proof only when the two agree.
        if all_hashes and all_hashes[-1] == leaf_hash and leaf_index == tree_size - 1:
            result["inclusion_proof"] = _compute_inclusion_proof(
                leaf_index, all_hashes, version
            )
        return result

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    def current_root(self) -> str | None:
        self._ensure_connected()
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT root_hash FROM nova_seal_tree_heads ORDER BY tree_size DESC LIMIT 1"
            )
            row = cur.fetchone()
        return _head_hash(row[0]) if row else None

    def tree_size(self) -> int:
        self._ensure_connected()
        with self._conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM nova_seal_leaves")
            row = cur.fetchone()
        return int(row[0])

    def get_leaf(self, leaf_index: int) -> dict[str, object] | None:
        self._ensure_connected()
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT entry_json FROM nova_seal_leaves WHERE leaf_index = %s",
                (leaf_index,),
            )
            row = cur.fetchone()
        return None if row is None else _entry_body(row[0], leaf_index)

    @_one_at_a_time
    def get_leaf_hash(self, leaf_index: int) -> str:
        """Return the stored leaf_hash for leaf_index (used for inclusion proof verification)."""
        self._ensure_connected()
        try:
            with self._conn.cursor() as cur:
                cur.execute(
                    "SELECT leaf_hash FROM nova_seal_leaves WHERE leaf_index = %s",
                    (leaf_index,),
                )
                row = cur.fetchone()
        finally:
            # A sealer may read this and then not write for hours. An open transaction
            # would be cut by idle_in_transaction_session_timeout, and a failed read
            # leaves it aborted: every later statement on the connection then fails.
            self._conn.rollback()
        if row is None:
            raise MerkleError(f"leaf_index {leaf_index} not found")
        if not _is_leaf_hash(row[0]):
            raise UnreadableLeafError(f"entry {leaf_index} has an unreadable hash")
        return str(row[0])

    def find_leaf_index(self, leaf_hash: str) -> int | None:
        """Return the lowest leaf_index whose leaf_hash is *leaf_hash* (see MerkleLog)."""
        self._ensure_connected()
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT MIN(leaf_index) FROM nova_seal_leaves WHERE leaf_hash = %s",
                (leaf_hash,),
            )
            row = cur.fetchone()
        return None if row is None or row[0] is None else int(row[0])

    def has_entries_for_keyid(self, keyid: str) -> bool:
        """True when the log holds a seal entry whose ``keyid`` is *keyid* (see MerkleLog)."""
        if not _is_keyid(keyid):
            return False
        self._ensure_connected()
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM nova_seal_leaves WHERE entry_json LIKE %s LIMIT 1",
                (_keyid_pattern(keyid),),
            )
            row = cur.fetchone()
        return row is not None or _any_entry_has(self._entry_jsons(), "keyid", keyid)

    def has_entry_for_capsule_id(self, capsule_id: str) -> bool:
        """Exact ``capsule_id`` match over parsed entries, never a pattern (see MerkleLog)."""
        return _any_entry_has(self._entry_jsons(), "capsule_id", capsule_id)

    def has_entry_for_run_id(self, run_id: str) -> bool:
        """Exact ``run_id`` match over parsed entries (see MerkleLog)."""
        return _any_entry_has(self._entry_jsons(), "run_id", run_id)

    def run_entries(self, run_id: str) -> list[dict[str, Any]]:
        """Every stored seal entry whose ``run_id`` equals *run_id* exactly."""
        return _entries_where(self._entry_jsons(), "run_id", run_id)

    def names_a_run(self) -> bool:
        """True when a stored seal entry carries a ``run_id``."""
        return _group_by_run(self._entry_jsons()).names_a_run()

    def _entry_jsons(self) -> Iterator[str | None]:
        """Every entry body; None for one that is not text."""
        self._ensure_connected()
        with self._conn.cursor() as cur:
            cur.execute("SELECT entry_json FROM nova_seal_leaves")
            for (stored,) in cur:
                yield _stored_text(stored)

    def get_inclusion_proof(self, leaf_index: int) -> list[str]:
        version = self.root_version
        return _compute_inclusion_proof(leaf_index, _readable(self._all_leaf_hashes()), version)

    def verify_entry(self, leaf_index: int) -> bool:
        version = self.root_version
        all_hashes = self._all_leaf_hashes()
        if leaf_index < 0 or leaf_index >= len(all_hashes):
            return False
        root = self.current_root()
        if root is None:
            return False
        proof = _compute_inclusion_proof(leaf_index, _readable(all_hashes), version)
        return verify_inclusion_proof(
            all_hashes[leaf_index], leaf_index, proof, root, len(all_hashes),
            root_version=version,
        )

    def compute_root_at_size(
        self, tree_size: int, *, root_version: int | None = None
    ) -> str | None:
        """Recompute the root of the first *tree_size* stored leaves (see MerkleLog)."""
        version = self.root_version if root_version is None else root_version
        all_hashes = self._all_leaf_hashes()
        if not _is_size(tree_size) or tree_size > len(all_hashes):
            return None
        return compute_root(_readable(all_hashes[:tree_size]), root_version=version)

    def consistency_proof(
        self, old_size: int, new_size: int | None = None
    ) -> dict[str, Any]:
        """Build a consistency proof from *old_size* to *new_size* (ADR-0041 v0.2)."""
        version = self.root_version
        all_hashes = self._all_leaf_hashes()
        return _build_consistency_proof(
            all_hashes,
            old_size,
            new_size if new_size is not None else len(all_hashes),
            version,
        )

    def root_at_size(self, tree_size: int) -> str | None:
        """Stored tree head at *tree_size*, if recorded."""
        self._ensure_connected()
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT root_hash FROM nova_seal_tree_heads WHERE tree_size = %s",
                (tree_size,),
            )
            row = cur.fetchone()
        return _head_hash(row[0]) if row else None

    # ------------------------------------------------------------------
    # Consistency verification
    # ------------------------------------------------------------------

    @staticmethod
    def _entry_errors(leaf_index: int, leaf_hash: object, stored: object) -> list[str]:
        """Compare one entry body with its leaf hash. An unreadable hash is reported apart."""
        entry_json = _stored_text(stored)
        if entry_json is None:
            return [_unreadable_body_error(leaf_index)]
        if not isinstance(leaf_hash, str) or not _is_leaf_hash(leaf_hash):
            return []
        expected = _leaf_hash(entry_json.encode("utf-8"))
        if expected == leaf_hash:
            return []
        return [f"leaf {leaf_index}: stored={leaf_hash[:16]}… expected={expected[:16]}…"]

    def _every_head_errors(self, leaf_hashes: list[str], version: int) -> list[str]:
        """Compare the stored head of every earlier size: most of the time of a check.

        Its own method so that the nightly test can time it apart from the rest.
        """
        with self._conn.cursor() as cur:
            cur.execute("SELECT tree_size, root_hash FROM nova_seal_tree_heads")
            heads = {int(size): _stored_text(root) for size, root in cur.fetchall()}
        earlier = _earlier_head_errors(heads, leaf_hashes, version)
        if earlier:
            earlier.append(_PG_RACE_NOTE)
        return [*_unreadable_head_errors(heads), *earlier]

    def verify_consistency(self, *, full: bool = False) -> ConsistencyResult:
        """Verify Merkle log consistency.

        Fast path (default): spot-checks up to SAMPLE_SIZE random leaves, then
        reads all leaf_hashes (not entry_json) to recompute the root of every size
        and compare each with its stored tree head.
        "Fast" is relative to ``full=True`` only — the root pass is O(N log N) and
        takes most of the time.  That pass is the guarantee and is never
        sampled (ADR-0268); the former Scale-S4 target of p99 < 200 ms is
        withdrawn.  See the module docstring for the measurement and why.

        Full audit (``full=True``): also re-hashes every entry_json to verify
        each stored leaf_hash.  O(N) Python SHA-256 calls; slow at large N.
        """
        self._ensure_connected()
        errors: list[str] = []
        version = self.root_version

        # The largest head is read before the leaves are counted: a head is committed
        # with its leaf, so an append running meanwhile cannot put it above the count.
        with self._conn.cursor() as cur:
            cur.execute("SELECT MAX(tree_size) FROM nova_seal_tree_heads")
            top_row = cur.fetchone()
        with self._conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM nova_seal_leaves")
            leaf_count: int = int(cur.fetchone()[0])
        errors.extend(_removed_leaf_errors(top_row[0] if top_row else None, leaf_count))

        if leaf_count == 0:
            return ConsistencyResult(
                leaf_count=0,
                root_hash=_empty_hash(),
                consistent=not errors,
                errors=errors,
                root_version=version,
            )

        # ------ Sampled spot-check (fast path always runs) ------
        sample_size = min(_SAMPLE_SIZE, leaf_count)
        # Sample from the leaf_index values that EXIST, not from range(leaf_count): a log with
        # gaps has leaves whose index is >= COUNT(*), which a range never reaches, so an edited
        # entry there went undetected (review trust-evidence-13).
        with self._conn.cursor() as cur:
            cur.execute("SELECT leaf_index FROM nova_seal_leaves ORDER BY leaf_index")
            stored_indices: list[int] = [int(row[0]) for row in cur.fetchall()]
        if leaf_count <= sample_size:
            # Small log: check all entries
            sample_indices: list[int] = stored_indices
        else:
            # Cryptographic RNG: the sampled leaves are the only defense
            # against an entry whose entry_json was edited while its stored
            # leaf_hash was left intact, so the choice must be unpredictable.
            sample_indices = secrets.SystemRandom().sample(stored_indices, sample_size)
        sampled = set(sample_indices)  # membership in a list made full=True O(N x sample)

        with self._conn.cursor() as cur:
            placeholders = ",".join(["%s"] * len(sample_indices))
            cur.execute(
                f"SELECT leaf_index, leaf_hash, entry_json FROM nova_seal_leaves"  # noqa: S608
                f" WHERE leaf_index IN ({placeholders})",
                sample_indices,
            )
            sample_rows = cur.fetchall()

        for idx, stored_hash, stored in sample_rows:
            errors.extend(self._entry_errors(idx, stored_hash, stored))

        # ------ Full entry re-hash (opt-in) ------
        if full and leaf_count > sample_size:
            with self._conn.cursor() as cur:
                cur.execute(
                    "SELECT leaf_index, leaf_hash, entry_json FROM nova_seal_leaves"
                    " ORDER BY leaf_index"
                )
                # Stream in batches to avoid loading all 1M rows at once
                while True:
                    batch = cur.fetchmany(10_000)
                    if not batch:
                        break
                    for idx, stored_hash, stored in batch:
                        if idx not in sampled:  # else already checked
                            errors.extend(self._entry_errors(idx, stored_hash, stored))

        # ------ Root recomputation from stored leaf_hashes ------
        # Read only leaf_hash (not entry_json) — fast streaming read.
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT leaf_hash FROM nova_seal_leaves ORDER BY leaf_index"
            )
            all_leaf_hashes: list[str] = [row[0] for row in cur.fetchall()]

        # An append after stored_indices was read adds leaves at the end, never before one.
        unreadable = [] if _all_readable(all_leaf_hashes) else [
            (position, stored_indices[position] if position < len(stored_indices) else position)
            for position, value in enumerate(all_leaf_hashes)
            if not _is_leaf_hash(value)
        ]
        errors.extend(_unreadable_leaf_errors(unreadable))
        if unreadable:  # only the heads of the sizes below the first one can be checked
            all_leaf_hashes = all_leaf_hashes[: unreadable[0][0] + 1]
        computed_root = "" if unreadable else compute_root(all_leaf_hashes, root_version=version)

        errors.extend(self._every_head_errors(all_leaf_hashes, version))

        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT root_hash FROM nova_seal_tree_heads WHERE tree_size = %s",
                (leaf_count,),
            )
            head_row = cur.fetchone()

        stored_head = None if head_row is None else _stored_text(head_row[0])
        if head_row is None:
            errors.append(f"no tree_head found for size {leaf_count}")
        elif stored_head is not None and not unreadable and stored_head != computed_root:
            errors.append(
                f"root mismatch at size {leaf_count}: "
                f"stored={stored_head[:16]}… computed={computed_root[:16]}…"
            )

        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM nova_seal_tree_heads"
                " WHERE COALESCE(root_version, 1) <> %s",
                (version,),
            )
            mixed = cur.fetchone()
        if mixed is not None and int(mixed[0]) > 0:
            errors.append(
                f"{int(mixed[0])} tree head(s) carry a root_version other than this log's "
                f"(v{version}) — written by a NovaFabric release that predates ADR-0313?"
            )

        return ConsistencyResult(
            leaf_count=leaf_count,
            root_hash=computed_root,
            consistent=len(errors) == 0,
            errors=errors,
            root_version=version,
        )


# ---------------------------------------------------------------------------
# Factory: open_merkle_log() — routes to SQLite or Postgres by URI
# ---------------------------------------------------------------------------


def open_merkle_log(uri: Union[str, Path]) -> "MerkleLog | PostgresMerkleLog":
    """Return the appropriate Merkle log backend for *uri*.

    - ``Path`` or a plain path string → ``MerkleLog`` (SQLite, default)
    - ``postgres://``, ``postgresql://`` or ``postgresql+psycopg://`` →
      ``PostgresMerkleLog`` (connects lazily)
    - any other ``scheme:/…`` string → ``MerkleLocationError`` (a ``ValueError``):
      it is never opened, or created, as a file (audit H2)
    - a path inside a capsule → ``MerkleLocationError`` (from ``MerkleLog`` itself):
      writing the log there would change the evidence

    Install Postgres support: ``pip install novafabric[seal-postgres]``
    """
    from novafabric.trust.novaseal.log_location import normalize_location  # noqa: PLC0415

    location = normalize_location(uri)
    if isinstance(location, str):
        return PostgresMerkleLog(location)
    return MerkleLog(location)


def open_existing_merkle_log(
    location: Union[str, Path, None],
    *,
    read_only: bool = False,
) -> "MerkleLog | PostgresMerkleLog | None":
    """Open the Merkle log at *location* for verification, or None when it does not exist.

    Verification must never *create* a log: an empty one proves nothing and
    would litter an auditor's machine (ADR-0297 S2). A Postgres DSN is opened as
    given; a SQLite path only when the file already exists. With *read_only* a
    SQLite log is opened ``mode=ro`` (no schema, migration or root-version write),
    and a Postgres DSN raises :class:`MerkleError` — its constructor runs DDL.
    """
    from novafabric.trust.novaseal.log_location import (  # noqa: PLC0415
        normalize_location,
        redact_location,
    )

    if location is None or not str(location):
        return None
    resolved = normalize_location(location)
    if isinstance(resolved, str):
        if read_only:
            raise MerkleError(
                f"the Postgres Merkle log {redact_location(resolved)} cannot be opened "
                "read-only here"
            )
        return PostgresMerkleLog(resolved)
    if not resolved.is_file():
        return None
    return MerkleLog(resolved, read_only=read_only)

# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Lazy parent/child tree assembler — read path (cap-003, FR-12, FR-13).

FR-12: Accept any valid child capsule regardless of parent presence.
FR-13: Assemble tree lazily at query time via indexed join on parent_run_id.

The assembler operates on a spool directory of capsule.json files and does
NOT require a database — it uses os.scandir() + indexed dict joins at read time.
This is suitable for local-mode operation (SQLite-backed index for server mode
would extend this interface via a subclass).
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from novafabric._capsule_fs import read_capsule_member_or_none
from novafabric._capsule_manifest import (
    SEALED_ENVELOPE,
    CapsuleManifestError,
    read_capsule_manifest,
)

logger = logging.getLogger(__name__)

_ORPHAN_LABEL = "unknown"

#: The file a capsule's parent and role are read from. A seal vouches for them only
#: when its digests name this file and the bytes still match.
_MEMBERSHIP_FILE = "capsule.json"

#: Upper bound on one capsule.json read during a spool scan (same cap as the
#: other capsule manifest readers, e.g. ``_capsule_manifest.py``).
_MAX_MANIFEST_BYTES = 16 * 1024 * 1024


class CyclicLineageError(Exception):
    """Raised when a circular parent reference is detected during tree assembly."""


class TreeDepthExceededError(Exception):
    """Raised when a capsule tree is deeper than ``MAX_TREE_DEPTH``.

    Bounds the recursive assembler so a pathologically deep (but acyclic) tree
    fails with a clear, named error instead of a bare ``RecursionError``.
    """


# Maximum parent→child nesting depth. Kept well below Python's default recursion
# limit (~1000) so assembly fails cleanly before the interpreter stack does.
MAX_TREE_DEPTH = 500


@dataclass
class CapsuleNode:
    """A node in the assembled capsule tree."""

    run_id: str
    global_run_id: str
    parent_run_id: str | None
    capsule_role: str
    status: str
    capsule_dir: Path
    children: list["CapsuleNode"] = field(default_factory=list)
    is_synthetic: bool = False
    #: Whether ``parent_run_id`` and ``capsule_role`` rest on signed content: True when
    #: a valid seal names ``capsule.json`` and the file still matches it, False when the
    #: capsule is sealed and the seal does not cover it (edited, added after sealing, or
    #: a broken seal), None when not asked, or the capsule is unsealed (nothing to check).
    membership_verified: bool | None = None


@dataclass
class AssembledTree:
    """Result of a lazy tree assembly query."""

    root: CapsuleNode
    total_nodes: int
    orphan_children: list[CapsuleNode]  # children with unknown parent


class CapsuleTreeAssembler:
    """Lazy tree assembler over a local capsule spool directory (FR-13).

    Scans <spool_dir>/<run_id>/capsule.json files and builds an indexed join
    on parent_run_id at query time — no persistent index required.
    """

    def __init__(self, spool_dir: Path) -> None:
        self._spool = spool_dir
        #: run_id -> the directory its manifest was read from, filled by a scan.
        self._dirs: dict[str, Path] = {}

    def _scan_capsules(self) -> dict[str, dict[str, Any]]:
        """Return {run_id: manifest} for all capsule.json files in spool."""
        manifests: dict[str, dict[str, Any]] = {}
        if not self._spool.is_dir():
            return manifests

        for entry in sorted(self._spool.iterdir()):
            if not entry.is_dir():
                continue
            manifest_path = entry / "capsule.json"
            # Never through a link, never into a FIFO or device, never past
            # _MAX_MANIFEST_BYTES: a plain read_text() here followed a planted
            # symlink out of the spool and blocked forever on a FIFO (which
            # hung `nova run show --with-children` and GET /api/runs/{id}/tree).
            # A refused file is logged as capsule_file_not_followed and skipped.
            text = read_capsule_member_or_none(
                manifest_path,
                operation="capsule tree assembly",
                max_bytes=_MAX_MANIFEST_BYTES,
            )
            if text is None:
                continue
            try:
                data = json.loads(text)
            except ValueError as exc:
                logger.debug("tree_assembler: skipping %s: %s", manifest_path, exc)
                continue
            if not isinstance(data, dict):
                logger.debug("tree_assembler: skipping %s: not a JSON object", manifest_path)
                continue
            run_id = data.get("run_id")
            if isinstance(run_id, str) and run_id:
                manifests[run_id] = data
                self._dirs[run_id] = entry
        return manifests

    def _status(self, manifest: dict[str, Any]) -> str:
        """The run's status: the signed manifest's when sealed, else capsule.json's."""
        directory = self._dirs.get(manifest["run_id"])
        if directory is None:
            return str(manifest.get("status", "unknown"))
        if os.path.lexists(directory / SEALED_ENVELOPE):
            try:
                sealed = read_capsule_manifest(directory, operation="capsule tree assembly")
            except CapsuleManifestError:
                # A sealed capsule never falls back to a file beside its seal.
                return "unknown"
            if sealed is not None:
                return str(sealed.data.get("status", "unknown"))
        else:
            from novafabric.compliance.export._seal_guard import seal_verdict_for_reading  # noqa: PLC0415

            if seal_verdict_for_reading(directory).coverage == "invalid":
                return "unknown"  # a removed seal: capsule.json is not the run's word
        return str(manifest.get("status", "unknown"))

    def _membership_verified(self, run_id: str) -> bool | None:
        """Whether a seal vouches for the capsule's ``capsule.json`` (see :class:`CapsuleNode`).

        Verifies the seal, so it is asked for only the capsules a caller presents.
        """
        directory = self._dirs.get(run_id)
        if directory is None:
            return None  # a synthetic placeholder: no capsule on disk
        from novafabric.compliance.export._seal_guard import seal_verdict_for_reading  # noqa: PLC0415

        # The profile `nova verify` loads, so a pinned signer CA applies: a seal from
        # a signer the profile does not trust vouches for nothing.
        coverage = seal_verdict_for_reading(directory, (_MEMBERSHIP_FILE,)).coverage
        return None if coverage == "absent" else coverage == "bound"

    def is_sealed(self, run_id: str) -> bool:
        """Whether the capsule of *run_id* carries or lost a seal (not whether it verifies).

        A removed seal counts: its run was sealed, so its tree is not a never-sealed one.
        """
        from novafabric.capsule._manifest_write import is_sealed  # noqa: PLC0415
        from novafabric.compliance.export._seal_guard import seal_verdict_for_reading  # noqa: PLC0415

        self._scan_capsules()
        directory = self._dirs.get(run_id)
        if directory is None:
            return False
        return is_sealed(directory) or seal_verdict_for_reading(directory).coverage != "absent"

    def get_children(
        self, parent_run_id: str, *, verify_membership: bool = False
    ) -> list[dict[str, Any]]:
        """Return all capsule manifests whose parent_run_id matches (FR-13).

        ``status`` is the signed one for a sealed run, as in :meth:`assemble_tree`.
        With ``verify_membership`` each carries ``membership_verified``
        (see :class:`CapsuleNode`).
        """
        all_manifests = self._scan_capsules()
        children = [
            {**m, "status": self._status(m)} for m in all_manifests.values()
            if m.get("parent_run_id") == parent_run_id
        ]
        if verify_membership:
            for child in children:
                child["membership_verified"] = self._membership_verified(child["run_id"])
        return children

    def assemble_tree(
        self,
        root_run_id: str,
        *,
        include_orphans: bool = True,
        verify_membership: bool = False,
    ) -> AssembledTree:
        """Assemble a capsule tree starting from root_run_id (FR-13).

        Orphan children (whose parent_run_id is set but parent not in spool)
        are included with parent label 'unknown' when include_orphans=True.
        With ``verify_membership`` every node carries ``membership_verified``
        (see :class:`CapsuleNode`); this verifies one seal per node.
        """
        all_manifests = self._scan_capsules()

        # Build parent_run_id index
        children_by_parent: dict[str, list[dict[str, Any]]] = {}
        for m in all_manifests.values():
            pid = m.get("parent_run_id")
            if pid:
                children_by_parent.setdefault(pid, []).append(m)

        # Find root
        root_manifest = all_manifests.get(root_run_id)
        if root_manifest is None:
            # Create a synthetic placeholder root for orphan parents
            root_manifest = {
                "run_id": root_run_id,
                "global_run_id": root_run_id,
                "parent_run_id": None,
                "capsule_role": "PARENT",
                "status": "unknown",
                "is_synthetic": True,
            }
        # Path-tracking set: detects circular parent references (A→B→A).
        _visiting: set[str] = set()

        def _build_node(m: dict[str, Any]) -> CapsuleNode:
            rid = m["run_id"]
            if rid in _visiting:
                raise CyclicLineageError(
                    f"Cyclic lineage detected: run_id '{rid}' forms a cycle"
                )
            # len(_visiting) is the current path depth (ancestors on the stack).
            if len(_visiting) >= MAX_TREE_DEPTH:
                raise TreeDepthExceededError(
                    f"Capsule tree exceeds MAX_TREE_DEPTH={MAX_TREE_DEPTH} at "
                    f"run_id '{rid}'"
                )
            _visiting.add(rid)
            node = CapsuleNode(
                run_id=rid,
                global_run_id=m.get("global_run_id", rid),
                parent_run_id=m.get("parent_run_id"),
                capsule_role=m.get("capsule_role", "STANDALONE"),
                status=self._status(m),
                capsule_dir=self._dirs.get(rid, self._spool / rid),
                is_synthetic=bool(m.get("is_synthetic", False)),
                membership_verified=self._membership_verified(rid) if verify_membership else None,
            )
            for child_m in children_by_parent.get(rid, []):
                node.children.append(_build_node(child_m))
            _visiting.discard(rid)
            return node

        root_node = _build_node(root_manifest)

        # Collect orphan children (have parent_run_id = root_run_id but root wasn't in spool)
        orphan_children: list[CapsuleNode] = []
        if include_orphans and root_manifest.get("is_synthetic"):
            for child_m in children_by_parent.get(root_run_id, []):
                orphan_children.append(
                    CapsuleNode(
                        run_id=child_m["run_id"],
                        global_run_id=child_m.get("global_run_id", child_m["run_id"]),
                        parent_run_id=_ORPHAN_LABEL,
                        capsule_role=child_m.get("capsule_role", "CHILD"),
                        status=self._status(child_m),
                        capsule_dir=self._dirs[child_m["run_id"]],
                        membership_verified=(
                            self._membership_verified(child_m["run_id"])
                            if verify_membership
                            else None
                        ),
                    )
                )

        # Count total nodes
        def _count(n: CapsuleNode) -> int:
            return 1 + sum(_count(c) for c in n.children)

        total = _count(root_node)

        return AssembledTree(
            root=root_node,
            total_nodes=total,
            orphan_children=orphan_children,
        )

    def list_orphan_children(self, parent_run_id: str) -> list[dict[str, Any]]:
        """Return children with parent_run_id set but no matching parent capsule.

        Orphan children have their parent_run_id preserved (FR-12).
        """
        all_manifests = self._scan_capsules()
        children = [
            m for m in all_manifests.values()
            if m.get("parent_run_id") == parent_run_id
        ]
        # Parent is orphan if not in spool
        if parent_run_id not in all_manifests:
            for c in children:
                c["_orphan_parent"] = True
        return children

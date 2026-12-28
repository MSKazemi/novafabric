"""Public ABC for lineage backend implementations."""

from __future__ import annotations

import abc
from collections.abc import Sequence
from typing import Any

from novafabric.lineage._types import LineageEdge

# NodeRow is the common dict shape returned by all query methods.
NodeRow = dict[str, Any]  # must contain: node_id (str), kind (str), ref (str)

#: Most replay-chain rows one answer of the CLI or a shard holds: a run replayed from
#: several runs has a row per path, so a small graph can have millions of them.
MAX_CHAIN_ROWS = 10_000


class AbstractLineageStore(abc.ABC):
    """ABC for lineage storage backends; subclass and implement all methods."""

    @abc.abstractmethod
    def insert(self, edge: LineageEdge) -> None:
        """Persist *edge* (and implied nodes) idempotently."""

    @abc.abstractmethod
    def provenance(self, run_id: str, depth: int) -> list[NodeRow]:
        """Return nodes reachable forward from *run_id* up to *depth* hops."""

    @abc.abstractmethod
    def blast_radius(self, run_id: str, max_depth: int) -> list[NodeRow]:
        """Return upstream nodes that could have influenced *run_id*."""

    @abc.abstractmethod
    def replay_chain(self, run_id: str) -> list[NodeRow]:
        """Return ordered replay-chain nodes anchored at *run_id*."""

    def edge_records(self, edge_ids: Sequence[str]) -> dict[str, dict[str, Any]] | None:
        """The stored record of each of *edge_ids* that the store holds.

        A record is what :meth:`~novafabric.lineage._types.LineageEdge.as_dict` returned.
        ``None``: this backend cannot give records back, so a migration into it reports
        every field beyond the graph itself as not carried.
        """
        return None

    def replay_chain_cut(self, run_id: str) -> bool:
        """Might :meth:`replay_chain` have stopped at its 100-step bound?

        A backend that can tell a cut chain from one of exactly 100 overrides this.
        """
        return len(self.replay_chain(run_id)) >= 100

    def replay_chain_bounded(self, run_id: str, limit: int) -> tuple[list[NodeRow], bool]:
        """At most *limit* rows of :meth:`replay_chain`, and whether any were left out.

        This default slices a whole chain; a backend that can stop its walk overrides it.
        """
        rows = self.replay_chain(run_id)
        return rows[:limit], len(rows) > limit or self.replay_chain_cut(run_id)

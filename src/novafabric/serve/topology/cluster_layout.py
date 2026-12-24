"""Where the clusters of the agent graph are drawn.

The clusters are laid out, not their members: networkx's ``spring_layout`` of 500 or
more nodes needs SciPy, which NovaFabric does not depend on, and there are far fewer
clusters than nodes. A member is then placed inside its own cluster's area.

Two promises, for any input: the same nodes and links give the same positions, in
whatever order they arrived, and two clusters are never closer than ``MIN_GAP``.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from itertools import count

import networkx as nx  # type: ignore[import-untyped]

logger = logging.getLogger(__name__)

Point = tuple[float, float]

#: The smallest distance between two cluster centres.
MIN_GAP = 1.0
#: Members stay this close to their cluster's centre, so two clusters never overlap.
MEMBER_RADIUS = 0.4 * MIN_GAP
#: The force layout compares every pair in every step. Above this many clusters they go on
#: a spiral, linked clusters one after the other. Below 500, where SciPy would be needed.
MAX_FORCE_CLUSTERS = 400

_GOLDEN_ANGLE = math.pi * (3.0 - math.sqrt(5.0))


@dataclass(frozen=True)
class Placement:
    """A centre for every cluster."""

    centres: dict[int, Point]
    #: False: the force layout failed and the spiral stands in for it.
    computed: bool


def spiral(index: int, spacing: float) -> Point:
    """Point *index* of a sunflower spiral: an even spread in which no two points meet."""
    radius = spacing * math.sqrt(index + 0.5)
    angle = index * _GOLDEN_ANGLE
    return radius * math.cos(angle), radius * math.sin(angle)


def members_around(centre: Point, total: int) -> list[Point]:
    """*total* different points within ``MEMBER_RADIUS`` of *centre*."""
    spacing = MEMBER_RADIUS / math.sqrt(max(total, 1))
    points = (spiral(i, spacing) for i in range(total))
    return [(centre[0] + x, centre[1] + y) for x, y in points]


def group_nodes(
    nodes: Iterable[str], edges: Iterable[tuple[str, str]], resolution: float = 1.0
) -> dict[str, int]:
    """The Louvain cluster of every node.

    Sorted first: Louvain visits the nodes in the graph's order, so the order in which
    runs were read would otherwise change the clusters.
    """
    import community as community_louvain  # type: ignore[import-untyped]  # python-louvain

    graph = nx.Graph()
    graph.add_nodes_from(sorted(nodes))
    graph.add_edges_from(sorted((min(u, v), max(u, v)) for u, v in edges))
    partition: dict[str, int] = community_louvain.best_partition(
        graph, resolution=resolution, random_state=42
    )
    return partition


def place_clusters(
    sizes: Mapping[int, int], links: Mapping[tuple[int, int], int], *, seed: int = 42
) -> Placement:
    """Place clusters (id to member count); *links* counts the edges between two of them."""
    weights: dict[tuple[int, int], int] = {}
    for (a, b), n in links.items():
        if a != b:
            pair = (min(a, b), max(a, b))
            weights[pair] = weights.get(pair, 0) + n
    # Largest first: the largest keep their place when two are too close.
    order = sorted(sizes, key=lambda c: (-sizes[c], c))
    graph = nx.Graph()
    graph.add_nodes_from(order)
    graph.add_weighted_edges_from((a, b, n) for (a, b), n in sorted(weights.items()))

    if len(order) > MAX_FORCE_CLUSTERS:
        return Placement(_on_spiral(graph, order), computed=True)
    try:
        return Placement(_kept_apart(_force(graph, seed), order), computed=True)
    except Exception:
        logger.warning("cluster layout failed; clusters are on a spiral", exc_info=True)
        return Placement(_on_spiral(graph, order), computed=False)


def _force(graph: nx.Graph, seed: int) -> dict[int, Point]:
    """A force layout with room for ``MIN_GAP`` between its clusters."""
    if len(graph) < 2:
        return dict.fromkeys(graph, (0.0, 0.0))
    scale = MIN_GAP * math.sqrt(len(graph))
    found = nx.spring_layout(graph, seed=seed, scale=scale)
    points = {c: (float(p[0]), float(p[1])) for c, p in found.items()}
    if not all(math.isfinite(v) for p in points.values() for v in p):
        raise ValueError("the force layout gave a position that is not a number")
    return points


def _kept_apart(wanted: Mapping[int, Point], order: list[int]) -> dict[int, Point]:
    """Every cluster at its wanted place, or at the nearest free one on a spiral round it."""
    placed: dict[int, Point] = {}
    for c in order:
        x, y = wanted[c]
        # Ends: the spiral grows without bound, and the clusters already placed do not.
        for i in count():
            dx, dy = (0.0, 0.0) if i == 0 else spiral(i, MIN_GAP / 2)
            point = (x + dx, y + dy)
            if all(math.dist(point, other) >= MIN_GAP for other in placed.values()):
                placed[c] = point
                break
    return placed


def _on_spiral(graph: nx.Graph, order: list[int]) -> dict[int, Point]:
    """Clusters on a sunflower spiral, each group of linked clusters in one stretch."""
    seen: dict[int, None] = {}
    for start in order:
        if start not in seen:
            seen.update(dict.fromkeys(nx.bfs_tree(graph, start, sort_neighbors=sorted)))
    # Neighbours on this spiral are more than 1.5 spacings apart.
    return {c: spiral(i, MIN_GAP) for i, c in enumerate(seen)}

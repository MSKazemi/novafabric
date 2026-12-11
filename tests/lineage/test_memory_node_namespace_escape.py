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

"""A namespaced memory ref is ``<escaped namespace>:<key>``: no two pairs share a node.

``f"{namespace}:{key}"`` made ``("a:b", "c")`` and ``("a", "b:c")`` the same
ref ``a:b:c``, so two agents' memory items merged into one lineage node and
each back-trace showed the other's writers.
"""

from __future__ import annotations

import pytest

from novafabric.capture.events import MemoryOperationEvent
from novafabric.lineage._types import node_id_for
from novafabric.lineage.memory import (
    MEMORY_NODE_KIND,
    edges_for_event,
    memory_node,
    node_ref_for_memory,
    writers_of,
)


def test_colon_in_namespace_no_longer_collides_with_colon_in_key() -> None:
    a = memory_node("c", namespace="a:b")
    b = memory_node("b:c", namespace="a")
    assert a["node_id"] != b["node_id"]
    assert node_ref_for_memory("c", namespace="a:b") == "a%3Ab:c"
    assert node_ref_for_memory("b:c", namespace="a") == "a:b:c"


def test_percent_is_escaped_so_an_escape_cannot_be_forged() -> None:
    # "a%3Ab" typed literally must not equal the escaped form of "a:b".
    assert node_ref_for_memory("c", namespace="a%3Ab") == "a%253Ab:c"
    assert node_ref_for_memory("c", namespace="a%3Ab") != node_ref_for_memory("c", namespace="a:b")


@pytest.mark.parametrize("namespace", ["agent-1", "team_a", "ns.with.dots", "", "üñí"])
def test_namespace_without_colon_or_percent_keeps_its_old_node_id(namespace: str) -> None:
    """Existing graphs keep their ids: the pre-fix formula, unchanged."""
    old_ref = f"{namespace}:prefs"
    assert node_ref_for_memory("prefs", namespace=namespace) == old_ref
    assert memory_node("prefs", namespace=namespace)["node_id"] == node_id_for(
        MEMORY_NODE_KIND, old_ref
    )


def test_unnamespaced_key_is_unchanged() -> None:
    assert node_ref_for_memory("x:y") == "x:y"
    assert node_ref_for_memory("100%") == "100%"


def test_back_traces_stay_apart_for_colliding_pairs() -> None:
    def write(run_id: str, key: str) -> MemoryOperationEvent:
        return MemoryOperationEvent(
            run_id=run_id,
            capsule_id="01J0000000000000000000CAPS",
            operation="write",
            memory_key=key,
            timestamp_utc="2026-12-11T10:00:00Z",
        )

    edges = [
        *edges_for_event(write("run-1", "c"), namespace="a:b"),
        *edges_for_event(write("run-2", "b:c"), namespace="a"),
    ]
    assert writers_of(edges, "c", namespace="a:b") == ["run-1"]
    assert writers_of(edges, "b:c", namespace="a") == ["run-2"]

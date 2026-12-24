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

"""NovaFabric capsule — Phase 3 parent/child capsule hierarchy (cap-001 through cap-007)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from novafabric.capsule.schema import (
        CapsuleRole,
        ChildCapsule,
        ChildStatus,
        DistributionRole,
        EdgeType,
        FailMode,
        LineageEdgeV2,
        OrphanPlaceholder,
        ParentCapsule,
        ParentStatus,
    )

__all__ = [
    "CapsuleRole",
    "ChildCapsule",
    "ChildStatus",
    "DistributionRole",
    "EdgeType",
    "FailMode",
    "LineageEdgeV2",
    "OrphanPlaceholder",
    "ParentCapsule",
    "ParentStatus",
]


def __getattr__(name: str) -> Any:
    # On first use: every ``nova`` command imports this package for its manifest writer,
    # and building the parent and child models is work that few of them need.
    if name in __all__:
        from novafabric.capsule import schema

        return getattr(schema, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

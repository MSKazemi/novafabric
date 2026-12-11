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

"""The Kubernetes runner's ``secret_env`` option (experimental; follows ADR-0270).

``extra_env`` puts literal values into the Job object, which anyone with ``get job``
in the namespace can read and etcd stores. ``secret_env`` names an environment
variable and a key of a Kubernetes ``Secret`` instead; the runner writes a
``valueFrom.secretKeyRef`` entry and the kubelet fills in the value when the pod
starts. The value never passes through ``nova capture``, its argv or the Job object,
and the runner never reads the Secret (no new RBAC verb).

Accepted forms, the same routes as every other mapping option
(:mod:`novafabric.runners._options`):

- ``NAME=SECRET:KEY[,NAME2=SECRET2:KEY2]`` from ``--runner-option``;
- a JSON object of strings, ``'{"NAME":"SECRET:KEY"}'``;
- a mapping of strings from a config file.

Unlike ``extra_env``, nothing is skipped: a variable the operator asked to fill from
a Secret and silently did not get would surface as a workload failing to
authenticate. Every malformed item raises :class:`RunnerOptionError`, and the
message names the variable, never the value (an operator may paste a credential
where a reference belongs).
"""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from novafabric.runners._options import RunnerOptionError, coerce_str_dict

OPTION = "secret_env"

#: The names the other runners accept too (``_env.shell_safe_env``).
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
#: A Secret's name is a DNS-1123 subdomain (Kubernetes object-name rules).
_SECRET_NAME = re.compile(r"[a-z0-9]([-a-z0-9]*[a-z0-9])?(\.[a-z0-9]([-a-z0-9]*[a-z0-9])?)*")
#: A key in a Secret's ``data``.
_SECRET_KEY = re.compile(r"[-._a-zA-Z0-9]+")
_MAX_LEN = 253


@dataclass(frozen=True)
class SecretKeyRef:
    """One key of one Secret in the Job's namespace."""

    secret: str
    key: str

    def env_entry(self, name: str) -> dict[str, Any]:
        """The container ``env`` item that fills *name* from this key."""
        return {
            "name": name,
            "valueFrom": {"secretKeyRef": {"name": self.secret, "key": self.key}},
        }


def _ref(name: str, value: object) -> SecretKeyRef:
    if not isinstance(name, str) or not _ENV_NAME.fullmatch(name):
        raise RunnerOptionError(
            f"{OPTION} names must be shell identifiers; refused: {name!r}"
        )
    if not isinstance(value, str):
        raise RunnerOptionError(
            f"{OPTION}: the value of {name!r} must be a string SECRET:KEY, "
            f"got {type(value).__name__}"
        )
    secret, sep, key = value.strip().partition(":")
    if (
        not sep
        or len(secret) > _MAX_LEN
        or len(key) > _MAX_LEN
        or not _SECRET_NAME.fullmatch(secret)
        or not _SECRET_KEY.fullmatch(key)
    ):
        raise RunnerOptionError(
            f"{OPTION}: {name!r} must be SECRET:KEY — a Kubernetes Secret name "
            "(lowercase letters, digits, '-' and '.') and a key in it "
            "(letters, digits, '-', '_' and '.')"
        )
    return SecretKeyRef(secret=secret, key=key)


def _pairs_from_string(text: str) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for position, item in enumerate(text.split(","), start=1):
        item = item.strip()
        if not item:
            continue  # a trailing comma, as for extra_env
        if "=" not in item:
            raise RunnerOptionError(
                f"{OPTION}: item {position} is not NAME=SECRET:KEY"
            )
        name, _, value = item.partition("=")
        pairs.append((name.strip(), value.strip()))
    return pairs


def parse_secret_env(
    value: Any, *, reserved: Collection[str] = ()
) -> dict[str, SecretKeyRef]:
    """``secret_env`` as variable name → :class:`SecretKeyRef`, in the order given.

    ``None`` or an empty string means the option was not given. *reserved* names a
    variable the runner sets itself (the in-pod capsule directory), which a Secret
    may not replace.

    Raises:
        RunnerOptionError: any item is malformed, a name repeats, a name is
            reserved, or the option is neither a string nor a mapping.
    """
    if value is None:
        return {}
    if isinstance(value, str):
        if value.lstrip().startswith("{"):
            # Strict JSON (duplicate or empty names, non-string values refused).
            pairs: list[tuple[Any, Any]] = list(coerce_str_dict(value, name=OPTION).items())
        else:
            pairs = list(_pairs_from_string(value))
    elif isinstance(value, dict):
        pairs = list(value.items())
    else:
        raise RunnerOptionError(
            f"{OPTION} must be NAME=SECRET:KEY pairs or a mapping, "
            f"got {type(value).__name__}"
        )

    out: dict[str, SecretKeyRef] = {}
    for name, raw in pairs:
        ref = _ref(name, raw)
        if name in out:
            raise RunnerOptionError(f"{OPTION} names {name!r} more than once")
        if name in reserved:
            raise RunnerOptionError(
                f"{OPTION} may not set {name!r}: the runner sets it itself"
            )
        out[name] = ref
    return out

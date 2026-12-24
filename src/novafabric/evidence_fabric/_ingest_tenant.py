"""Which tenant the Evidence Fabric consumers store an event for.

What may say it, first to last:

1. The event itself (``tenant`` or an envelope's ``tenant_id``). A claim by whoever sent it.
2. The identity that the ingest point authenticated. Only ``POST /capsule`` has one, and it
   stamps it on every event (``collector_app``); a JetStream message does not say who
   published it, so the consumers have none.
3. The operator: ``NOVA_COLLECTOR_TENANT``, "this deployment has one tenant". It is the name
   ``POST /capsule`` already uses for it.
4. With none of them, a single-tenant deployment is the tenant ``default``, as it is for
   ``POST /capsule``, the cost store and ``nova serve``.

Whatever speaks must agree. An event that names another tenant than (2) or (3) is not stored
for either: (2) refuses it, (3) leaves it under ``UNKNOWN_TENANT``. (4) is only an assumption,
so it gives way: ``NOVAFABRIC_SERVE_TENANCY=multi`` turns it off, and so does the first event
that names a tenant of its own.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Final

from novafabric.evidence_fabric._event_fields import UNKNOWN_TENANT, named_tenants
from novafabric.serve.tenancy import ENV_TENANCY_MODE, TenancyMode, tenancy_mode

logger = logging.getLogger(__name__)

TENANT_ENV: Final[str] = "NOVA_COLLECTOR_TENANT"
DEFAULT_TENANT: Final[str] = "default"


def stated_tenant() -> str | None:
    """The one tenant the operator says this deployment has, ``None`` when unset or blank."""
    return os.environ.get(TENANT_ENV, "").strip() or None


def deployment_tenant() -> str:
    """The tenant of a single-tenant deployment: the stated one, else ``default``."""
    return stated_tenant() or DEFAULT_TENANT


class IngestTenant:
    """Gives each event the tenant of this deployment, where that is known to be right.

    Reads the environment once, when the consumer is made.
    """

    def __init__(self) -> None:
        self._stated = stated_tenant()
        single = tenancy_mode() is TenancyMode.single
        self._assumed = DEFAULT_TENANT if single and self._stated is None else None

    def stamp(self, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """*events* with their tenant; the ones passed in are not changed.

        An event that is not given one is stored under ``UNKNOWN_TENANT``, with a warning,
        by the accumulator.
        """
        if self._assumed is not None:
            for event in events:  # the whole batch first: its order must not matter
                if named_tenants(event) - {self._assumed, UNKNOWN_TENANT}:
                    self._assumed = None
                    logger.warning(
                        "evidence consumer: events name their own tenants, so this is not a "
                        "single-tenant deployment. From now on an event without a tenant is "
                        "stored under %r; earlier ones were stored under %r. Set %s=multi, or "
                        "%s when there is only one tenant.",
                        UNKNOWN_TENANT, DEFAULT_TENANT, ENV_TENANCY_MODE, TENANT_ENV,
                    )
                    break
        return [self._stamped(event) for event in events]

    def _stamped(self, event: dict[str, Any]) -> dict[str, Any]:
        named: set[Any] = named_tenants(event)
        if not named:
            tenant = self._stated or self._assumed
            return event if tenant is None else {**event, "tenant": tenant}
        if self._stated is not None and named != {self._stated}:
            return {**event, "tenant": UNKNOWN_TENANT}
        return event


__all__ = ["DEFAULT_TENANT", "TENANT_ENV", "IngestTenant", "deployment_tenant", "stated_tenant"]

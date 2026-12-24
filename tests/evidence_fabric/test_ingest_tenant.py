"""Which tenant a consumer stores an event for: the sources, their order, and who gives way.

``nova capture`` names no tenant. Kept under ``(unknown)``, its calls were in no report of an
install that has only one tenant, where there is nothing to be unsure about. A consumer now
gives such an event the deployment's tenant, unless the deployment has more than one.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any
from unittest.mock import MagicMock

import pytest

from novafabric.evidence_fabric._event_fields import UNKNOWN_TENANT, event_tenant
from novafabric.evidence_fabric._ingest_tenant import IngestTenant, deployment_tenant
from novafabric.evidence_fabric.queue_consumer import EventQueueConsumer

_STATED = {"NOVA_COLLECTOR_TENANT": "acme"}
_MULTI = {"NOVAFABRIC_SERVE_TENANCY": "multi"}

_NAMES_NONE: dict[str, Any] = {"run_id": "r", "event_type": "RunStarted", "tenant_id": None}


@pytest.fixture(autouse=True)
def _no_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (*_STATED, *_MULTI):
        monkeypatch.delenv(name, raising=False)


def _set(monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)


def _tenants(events: list[dict[str, Any]], consumer: IngestTenant | None = None) -> list[str]:
    return [event_tenant(event) for event in (consumer or IngestTenant()).stamp(events)]


@pytest.mark.parametrize(
    ("env", "names", "stored"),
    [
        # No setting: one tenant, "default", as for POST /capsule and nova serve.
        ({}, {}, "default"),
        ({"NOVA_COLLECTOR_TENANT": "  "}, {}, "default"),
        ({}, {"tenant_id": "default"}, "default"),
        ({}, {"tenant_id": "beta"}, "beta"),
        # The operator says which tenant there is.
        (_STATED, {}, "acme"),
        (_STATED, {"tenant_id": "acme"}, "acme"),
        (_STATED, {"tenant": "acme"}, "acme"),
        (_STATED, {"tenant_id": "beta"}, UNKNOWN_TENANT),  # the two disagree
        (_STATED, {"tenant": "beta"}, UNKNOWN_TENANT),
        (_STATED, {"tenant": "acme", "tenant_id": "beta"}, UNKNOWN_TENANT),
        # Several tenants: only the event can say, and nothing is assumed.
        (_MULTI, {}, UNKNOWN_TENANT),
        (_MULTI, {"tenant_id": "beta"}, "beta"),
        # One consumer for one tenant's own stream in a deployment that has several.
        ({**_MULTI, **_STATED}, {}, "acme"),
        ({**_MULTI, **_STATED}, {"tenant_id": "beta"}, UNKNOWN_TENANT),
    ],
)
def test_the_tenant_an_event_is_stored_for(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str], names: dict[str, str], stored: str
) -> None:
    _set(monkeypatch, env)
    event = {**_NAMES_NONE, **names}
    before = dict(event)
    assert _tenants([event]) == [stored]
    assert event == before


def test_an_event_that_names_its_tenant_ends_the_assumption(
    caplog: pytest.LogCaptureFixture,
) -> None:
    consumer = IngestTenant()
    with caplog.at_level(logging.WARNING):
        assert _tenants([_NAMES_NONE], consumer) == ["default"]
        assert caplog.text == ""
        # The whole batch: an event before the one that names a tenant is not guessed either.
        named = {**_NAMES_NONE, "tenant_id": "beta"}
        assert _tenants([_NAMES_NONE, named], consumer) == [UNKNOWN_TENANT, "beta"]
        assert _tenants([_NAMES_NONE, named], consumer) == [UNKNOWN_TENANT, "beta"]
    assert caplog.text.count("NOVAFABRIC_SERVE_TENANCY=multi") == 1


def test_the_deployments_tenant_for_a_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    assert deployment_tenant() == "default"
    _set(monkeypatch, _STATED)
    assert deployment_tenant() == "acme"


def _through_queue(events: list[dict[str, Any]]) -> tuple[MagicMock, Any]:
    async def run() -> tuple[MagicMock, Any]:
        store = MagicMock()
        consumer = EventQueueConsumer(store)
        for event in events:
            await consumer.publish(event)
        await consumer.stop()
        return store, consumer

    return asyncio.run(run())


def _through_nats(events: list[dict[str, Any]]) -> tuple[MagicMock, Any]:
    pytest.importorskip("nats")
    from novafabric.evidence_fabric.nats_consumer import NATSJetStreamConsumer

    store = MagicMock()
    consumer = NATSJetStreamConsumer(accumulator=store)
    asyncio.run(consumer._process_raw([json.dumps(event).encode() for event in events]))
    return store, consumer


@pytest.mark.parametrize("through", [_through_queue, _through_nats])
def test_both_consumers_store_calls_and_edges_for_the_stated_tenant(
    monkeypatch: pytest.MonkeyPatch, through: Any
) -> None:
    _set(monkeypatch, _STATED)
    edge = {"event_type": "lineage_edge", "from_ref": "a", "to_ref": "b", "edge_type": "t"}
    store, consumer = through([_NAMES_NONE, edge])
    (stored,) = store.ingest_capsule_events.call_args.args
    (stored_edge,) = store.ingest_edges.call_args.args
    assert [event_tenant(e) for e in (*stored, *stored_edge)] == ["acme", "acme"]
    assert consumer.stats["processed"] == 2


def test_an_event_set_aside_is_the_one_that_came(monkeypatch: pytest.MonkeyPatch) -> None:
    """Published again after the setting is corrected, it must not carry the old tenant."""
    _set(monkeypatch, _STATED)

    async def run() -> Any:
        store = MagicMock()
        store.ingest_capsule_events.side_effect = OSError("down")
        consumer = EventQueueConsumer(store)
        await consumer.publish(_NAMES_NONE)
        await consumer.stop()
        return consumer

    assert asyncio.run(run()).dead_letter == [_NAMES_NONE]

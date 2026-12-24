"""Runs in the Temporal SDK's environment for ``record.py``: ``sample.py ADDRESS WORKFLOW_ID``.

One workflow with two activities. ``reserve_stock`` fails once and succeeds on its
second attempt; ``send_receipt`` fails for good, and the workflow completes anyway.
All values are made up. ``CANARY`` marks what an import must not store by default.
"""

from __future__ import annotations

import asyncio
import sys
from datetime import timedelta

from temporalio import activity, workflow
from temporalio.client import Client
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError
from temporalio.worker import Worker

TASK_QUEUE = "nova-live"
# Without it the SDK writes the process id and the host name into the history.
IDENTITY = "nova-live-worker"


@activity.defn
async def reserve_stock(order: str) -> str:
    if activity.info().attempt == 1:
        raise ApplicationError(f"CANARY-RETRY no answer for {order}")
    return "CANARY-RESULT reserved"


@activity.defn
async def send_receipt(order: str) -> str:
    raise ApplicationError(f"CANARY-FAILURE no address for {order}", non_retryable=True)


@workflow.defn
class OrderWorkflow:
    @workflow.run
    async def run(self, order: str) -> str:
        await workflow.execute_activity(
            reserve_stock,
            order,
            start_to_close_timeout=timedelta(seconds=10),
            retry_policy=RetryPolicy(initial_interval=timedelta(seconds=1), maximum_attempts=2),
        )
        try:
            await workflow.execute_activity(
                send_receipt, order, start_to_close_timeout=timedelta(seconds=10)
            )
        except ActivityError:
            return "CANARY-OUTPUT reserved, no receipt"
        return "CANARY-OUTPUT reserved"


async def main(address: str, workflow_id: str) -> None:
    client = await Client.connect(address, identity=IDENTITY)
    async with Worker(
        client,
        task_queue=TASK_QUEUE,
        workflows=[OrderWorkflow],
        activities=[reserve_stock, send_receipt],
    ):
        await client.execute_workflow(
            OrderWorkflow.run,
            "CANARY-INPUT order 1",
            id=workflow_id,
            task_queue=TASK_QUEUE,
            execution_timeout=timedelta(seconds=60),
        )


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:]))

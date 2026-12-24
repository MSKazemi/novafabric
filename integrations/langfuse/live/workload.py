"""The workload ``overhead.py`` times: ``workload.py CALLS plain|langfuse TIMES``.

Makes CALLS model calls one after the other, with the OpenAI client or with Langfuse's
wrapper of it, and writes the seconds each took to the file TIMES.
"""

from __future__ import annotations

import json
import os
import sys
import time


def main(calls: str, client: str, times: str) -> None:
    if client == "langfuse":
        from langfuse.openai import OpenAI
    else:
        from openai import OpenAI
    named = {"name": "overhead-call"} if client == "langfuse" else {}
    taken = []
    with OpenAI(base_url=os.environ["NOVA_LIVE_MODEL_URL"], api_key="unused") as model:
        for number in range(int(calls)):
            began = time.perf_counter()
            model.chat.completions.create(
                model="nova-live-model",
                messages=[{"role": "user", "content": f"question {number}"}], **named)
            taken.append(time.perf_counter() - began)
    if client == "langfuse":
        from langfuse import get_client

        get_client().flush()
    with open(times, "w", encoding="utf-8") as file:
        json.dump(taken, file)


if __name__ == "__main__":
    main(*sys.argv[1:])

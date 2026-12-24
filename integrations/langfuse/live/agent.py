"""The synthetic agent that ``check.py`` captures. Its model is a stand-in on loopback.

``agent.py ok`` makes one model call and one tool call. ``agent.py fail`` adds a
model call and a tool call that fail, and exits 3.
"""

from __future__ import annotations

import os
import sys

import openai

from novafabric.capture import record


@record.tool(mutation_class="read-only")
def look_up(question: str) -> dict[str, str]:
    return {"answer": os.environ["NOVA_LIVE_RESULT"]}


@record.tool(mutation_class="read-only")
def look_up_broken(question: str) -> dict[str, str]:
    raise PermissionError(f"refused: {question}")


def main(mode: str) -> int:
    prompt = os.environ["NOVA_LIVE_PROMPT"]
    with openai.OpenAI(
        base_url=os.environ["NOVA_LIVE_MODEL_URL"], api_key="unused", max_retries=0, timeout=30
    ) as client:
        client.chat.completions.create(
            model="nova-live-model", messages=[{"role": "user", "content": prompt}])
        look_up(os.environ["NOVA_LIVE_ARGUMENT"])
        if mode == "ok":
            return 0
        try:
            client.chat.completions.create(
                model="nova-live-broken", messages=[{"role": "user", "content": prompt}])
        except openai.APIStatusError:
            pass
        try:
            look_up_broken(os.environ["NOVA_LIVE_ARGUMENT"])
        except PermissionError:
            pass
    return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))

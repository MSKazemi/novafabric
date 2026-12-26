"""A tiny agent traced by Langfuse's own SDK, which ``check.py`` runs under ``nova capture``.

``coexist.py ok`` makes one model call and one tool call. ``coexist.py fail`` adds a model
call and a tool call that fail, and exits 3. Its model is a stand-in on loopback.

The Langfuse part is what an instrumented agent already has: ``@observe`` and
``langfuse.openai``. ``record.tool`` is the one NovaFabric line: without it the capsule has
no record of a tool that is a plain Python function. There is no connector between the two.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from langfuse import get_client, observe
from langfuse.openai import OpenAI

from novafabric.capture import record


@record.tool(mutation_class="read-only")
@observe(name="look_up", as_type="tool")
def look_up(question: str) -> dict[str, str]:
    return {"answer": os.environ["NOVA_LIVE_RESULT"]}


@record.tool(mutation_class="read-only")
@observe(name="look_up_broken", as_type="tool")
def look_up_broken(question: str) -> dict[str, str]:
    raise PermissionError(f"refused: {question}")


@observe(name="support-agent")
def answer(mode: str) -> int:
    # Kept in a file of its own: printed, it would be in the capsule's copy of the output,
    # and the check that the two records know nothing of each other would mean nothing.
    Path(os.environ["NOVA_LIVE_TRACE_FILE"]).write_text(
        get_client().get_current_trace_id() or "", encoding="utf-8")
    prompt = os.environ["NOVA_LIVE_PROMPT"]
    with OpenAI(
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
        except Exception:  # the stand-in answers 500
            pass
        try:
            look_up_broken(os.environ["NOVA_LIVE_ARGUMENT"])
        except PermissionError:
            pass
    return 3


if __name__ == "__main__":
    code = answer(sys.argv[1])
    # Langfuse sends in the background. If it cannot be reached, its SDK logs that and
    # the run ends as it would have.
    get_client().flush()
    sys.exit(code)

"""Synthetic reference agent: one read-only tool call, then one model call.

CPU only and deterministic. ``run.py`` starts the loopback model and runs this
under ``nova capture``; the model reply is fixed and no provider is contacted.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import openai

from novafabric.capture import record

#: Counted in the tool body, so it does not depend on what capture recorded.
executions = 0


# The path differs per run and is not part of the call, so it is not recorded.
@record.tool(mutation_class="read-only", version="1", ignore=("path",))
def read_sentinel(path: str) -> str:
    """Return the sentinel text."""
    global executions
    executions += 1
    return Path(path).read_text(encoding="utf-8").strip()


def main() -> None:
    sentinel = read_sentinel(os.environ["REFERENCE_SENTINEL"])
    client = openai.OpenAI(api_key="synthetic-not-a-key", max_retries=0, timeout=30)
    client.chat.completions.create(
        model="synthetic-reference-1",
        messages=[{"role": "user", "content": f"Report the sentinel: {sentinel}"}],
    )
    Path(os.environ["REFERENCE_WITNESS"]).write_text(
        json.dumps({"tool_executions": executions}), encoding="utf-8"
    )


if __name__ == "__main__":
    main()

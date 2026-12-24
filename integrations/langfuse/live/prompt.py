"""Runs in the Langfuse SDK's environment for ``check.py`` and prints JSON.

Creates a prompt with two versions, fetches it by label and makes two generations
linked to it: one with the SDK, one through its OpenAI wrapper. Then the label is
moved to a third version, so that a later look-up would give another answer.
"""

from __future__ import annotations

import json
import os

from langfuse import Langfuse
from langfuse.openai import OpenAI

NAME = "nova-live/movie-critic"
MODEL = "nova-live-model"


def main() -> None:
    langfuse = Langfuse()  # LANGFUSE_BASE_URL and the two keys come from the environment
    for text in ("First: judge {{film}}", "Second: judge {{film}}"):
        langfuse.create_prompt(name=NAME, prompt=text, labels=["production"])
    prompt = langfuse.get_prompt(NAME, label="production", cache_ttl_seconds=0)
    messages = [{"role": "user", "content": os.environ["NOVA_LIVE_PROMPT"]}]
    with langfuse.start_as_current_observation(name="nova-live-sdk", as_type="span") as root:
        with langfuse.start_as_current_observation(
            name="direct", as_type="generation", model=MODEL, prompt=prompt, input=messages
        ) as generation:
            generation.update(output=os.environ["NOVA_LIVE_RESULT"],
                              usage_details={"input": 120, "output": 30})
        OpenAI(api_key="none", base_url=os.environ["NOVA_LIVE_MODEL_URL"]).chat.completions.create(
            model=MODEL, messages=messages, name="wrapper", langfuse_prompt=prompt)
        trace_id = root.trace_id
    langfuse.flush()
    langfuse.create_prompt(name=NAME, prompt="Third: judge {{film}}", labels=["production"])
    langfuse.shutdown()
    print(json.dumps({"name": prompt.name, "version": prompt.version, "trace_id": trace_id}))


if __name__ == "__main__":
    main()

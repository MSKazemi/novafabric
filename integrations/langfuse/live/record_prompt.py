"""Runs under ``nova capture`` for ``check.py``: records the prompts it loaded from Langfuse.

Creates a text prompt that holds a skill, with two versions, and a chat prompt. Loads each
by label, records it, compares a skill file with the text prompt, moves the label, and then
asks for a prompt that does not exist, with a fallback.
"""

from __future__ import annotations

import os
from pathlib import Path

from langfuse import Langfuse

from novafabric.capture import record

SKILL = "nova-live/skills/inspect"
CHAT = "nova-live/inspect-chat"
MISSING = "nova-live/no-such-prompt"


def main() -> None:
    langfuse = Langfuse()  # LANGFUSE_BASE_URL and the two keys come from the environment
    for text in ("First: inspect {{target}}\n", "Second: inspect {{target}}\n"):
        langfuse.create_prompt(name=SKILL, prompt=text, labels=["production"])
    langfuse.create_prompt(name=CHAT, type="chat", labels=["production"], prompt=[
        {"role": "system", "content": "Inspect {{target}}, read only."}])

    prompt = langfuse.get_prompt(SKILL, label="production", cache_ttl_seconds=0)
    reference = f"langfuse-prompt:{SKILL}@production"
    record.external_prompt(prompt, requested_ref=reference)
    skill = Path(os.environ["NOVA_LIVE_SKILL_FILE"])
    skill.write_text("Second: inspect {{target}}\n", encoding="utf-8")
    record.skill(reference, skill, prompt=prompt)
    chat = langfuse.get_prompt(CHAT, label="production", type="chat", cache_ttl_seconds=0)
    record.external_prompt(chat, requested_ref=f"langfuse-prompt:{CHAT}@production")

    langfuse.create_prompt(name=SKILL, prompt="Third: inspect {{target}}\n",
                           labels=["production"])
    fallback = langfuse.get_prompt(MISSING, label="production", fallback="Fallback text.",
                                   cache_ttl_seconds=0, max_retries=0)
    record.external_prompt(fallback, requested_ref=f"langfuse-prompt:{MISSING}@production")
    langfuse.shutdown()


if __name__ == "__main__":
    main()

from __future__ import annotations

import os


def resolve_prompt_uri(uri: str) -> str | None:
    """Return *uri* when a Langfuse server is configured, else ``None``. No network."""
    # LANGFUSE_HOST is the older name, which current Langfuse SDKs deprecate.
    if not (os.environ.get("LANGFUSE_BASE_URL") or os.environ.get("LANGFUSE_HOST")):
        return None
    return uri

"""Loads prompts from the MLflow Prompt Registry and records them; the ``prompt`` check runs it."""

import mlflow

from novafabric.capture import record


def load(ref: str) -> object:
    return mlflow.genai.load_prompt(ref, cache_ttl_seconds=0)


def main() -> None:
    alias = "prompts:/live-triage@production"
    for template in ("TEMPLATE-ONE {{ text }}", "TEMPLATE-TWO {{ text }}"):
        made = mlflow.genai.register_prompt("live-triage", template=template)
        mlflow.genai.set_prompt_alias("live-triage", alias="production", version=made.version)
        prompt = load(alias)
        record.external_prompt(prompt, requested_ref=alias)
    message = [{"role": "system", "content": "TEMPLATE-CHAT {{ text }}"}]
    mlflow.genai.register_prompt("live-chat", template=message)
    record.external_prompt(load("prompts:/live-chat/1"), requested_ref="prompts:/live-chat/1")
    # The object holds version 2, and the reference names version 1.
    record.external_prompt(prompt, requested_ref="prompts:/live-triage/1")


if __name__ == "__main__":
    main()

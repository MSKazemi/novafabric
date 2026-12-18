import json
import os

import openai

client = openai.OpenAI(
    api_key="sk-test-not-a-key",
    base_url=os.environ.get("AGENT_URL", "http://127.0.0.1:9/v1"),
    max_retries=0,
)
text, arguments = [], []
for chunk in client.chat.completions.create(
    model="m", messages=[{"role": "user", "content": "q"}], stream=True
):
    for choice in chunk.choices:
        if choice.delta.content:
            text.append(choice.delta.content)
        for call in choice.delta.tool_calls or []:
            if call.function.arguments:
                arguments.append(call.function.arguments)
print("".join(text), json.dumps(json.loads("".join(arguments)), sort_keys=True))

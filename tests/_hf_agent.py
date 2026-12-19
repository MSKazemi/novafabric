"""A workload that calls Hugging Face Inference Providers through the real client.

The agent drives ``huggingface_hub.InferenceClient`` / ``AsyncInferenceClient`` (the
package is imported, never stubbed) over an ``httpx2.MockTransport``, so no request
leaves the machine: the transport answers the router (``router.huggingface.co``, the
chat completion) and the Hub (``huggingface.co/api/...``: the model lookup a client with an
explicit provider makes to translate the model id, and a 2.x client's best-effort registry fetch). Every request the transport
receives is appended to ``AGENT_SIDE``; what the workload observed goes to ``AGENT_OUT``.

Answers carry ``HF_CANNED`` and name the model ``HF_REPLY_MODEL``, so a capture and a replay
run with different values show who answered, and the reply's model differs from the
request's (the router may answer with a model the caller did not name).

Plan steps (``AGENT_PLAN``): ``{"provider": None | "together" | ..., "stream": bool,
"async": bool, "prompt": str, "model": str}``.
"""

from __future__ import annotations

from pathlib import Path

AGENT_SOURCE = r'''
import asyncio, json, os

import httpx2
import huggingface_hub as hub

CANNED = os.environ.get("HF_CANNED", "capture-answer")
REPLY_MODEL = os.environ.get("HF_REPLY_MODEL", "acme/served-x")
SIDE = os.environ["AGENT_SIDE"]
COUNT = {"n": 0}
PROVIDERS = ("hf-inference", "together", "groq", "novita", "cerebras", "fireworks-ai")


def _json(obj, status=200):
    return httpx2.Response(status, json=obj)


def handler(request):
    with open(SIDE, "a") as fh:
        fh.write(f"hit {request.method} {request.url}\n")
    url = str(request.url)
    if "/api/models/" in url:  # the client's provider lookup, a Hub call
        mapping = {
            name: {"status": "live", "providerId": f"acme/tiny-{name}", "task": "conversational"}
            for name in PROVIDERS
        }
        return _json({"id": "acme/tiny", "sha": "a" * 40, "pipeline_tag": "text-generation",
                      "tags": ["conversational"], "inferenceProviderMapping": mapping})
    if request.method == "GET":  # the 2.x client's best-effort agent-harness registry fetch
        return _json({"harnesses": []})
    body = json.loads(request.content or b"{}")
    COUNT["n"] += 1
    text = f"{CANNED} number {COUNT['n']}"
    if body.get("stream"):
        events = [
            {"id": "c1", "object": "chat.completion.chunk", "created": 1, "model": REPLY_MODEL,
             "choices": [{"index": 0, "delta": {"role": "assistant",
                                                "content": word if i == 0 else " " + word},
                          "finish_reason": None}]}
            for i, word in enumerate(text.split(" "))
        ]
        events.append({"id": "c1", "object": "chat.completion.chunk", "created": 1,
                       "model": REPLY_MODEL,
                       "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                       "usage": {"prompt_tokens": 5, "completion_tokens": 4, "total_tokens": 9}})
        payload = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"
        return httpx2.Response(200, content=payload.encode(),
                               headers={"content-type": "text/event-stream"})
    return _json({"id": "c1", "object": "chat.completion", "created": 1, "model": REPLY_MODEL,
                  "choices": [{"index": 0, "finish_reason": "stop",
                               "message": {"role": "assistant", "content": text}}],
                  "usage": {"prompt_tokens": 5, "completion_tokens": 4, "total_tokens": 9}})


async def ahandler(request):
    return handler(request)


hub.set_client_factory(lambda: httpx2.Client(transport=httpx2.MockTransport(handler)))
hub.set_async_client_factory(
    lambda: httpx2.AsyncClient(transport=httpx2.MockTransport(ahandler)))


def _kwargs(step):
    return {"model": step.get("model", "acme/tiny"),
            "messages": [{"role": "user", "content": step.get("prompt", "hi")}],
            "max_tokens": 4, "temperature": 0}


def one(step):
    client = hub.InferenceClient(provider=step.get("provider"), api_key="hf_tok-1")
    out = client.chat_completion(stream=bool(step.get("stream")), **_kwargs(step))
    if step.get("stream"):
        chunks = list(out)
        return {"text": "".join(c.choices[0].delta.content or "" for c in chunks if c.choices),
                "model": chunks[0].model, "chunks": len(chunks)}
    return {"text": out.choices[0].message.content, "model": out.model}


async def one_async(step):
    client = hub.AsyncInferenceClient(provider=step.get("provider"), api_key="hf_tok-1")
    out = await client.chat_completion(stream=False, **_kwargs(step))
    return {"text": out.choices[0].message.content, "model": out.model}


out = []
for step in json.loads(os.environ["AGENT_PLAN"]):
    try:
        out.append(asyncio.run(one_async(step)) if step.get("async") else one(step))
    except Exception as exc:
        if not step.get("catch"):
            raise
        out.append({"error": type(exc).__name__, "message": str(exc)[:300]})
with open(os.environ["AGENT_OUT"], "w") as fh:
    json.dump(out, fh)
hub.close_session()
'''


def write_agent(directory: Path) -> Path:
    path = directory / "hf_agent.py"
    path.write_text(AGENT_SOURCE, encoding="utf-8")
    return path

# Export a run over OTLP, next to Langfuse

**Status: experimental.** These two scripts were run against each other only, **not against a Langfuse
server**. The export function they use was; see
[the live check](../../integrations/langfuse/README.md).

| File | What it does |
|---|---|
| `local_receiver.py` | Loopback stand-in for a traces endpoint; writes the request body to a file |
| `export_run.py` | Sends one capsule's call metadata to the URL you give |

Follow [Use NovaFabric next to Langfuse](../../docs/tutorials/use-novafabric-with-langfuse.md).
The demo needs no API key: it reuses the mock model in [`blackbox_demo/`](../blackbox_demo/).

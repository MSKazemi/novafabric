# AI gateway receipts

**Status: experimental.** Library API only; there is no CLI command. Nothing in NovaFabric
creates a receipt during capture, stores one in a Run Capsule, seals it, or talks to a
gateway. No gateway product has been tested against it. The shape can change.

A gateway receipt records one model call made through an AI gateway: the route the client was
configured to call, what was reported about the call, and where each number came from. The
schema is [`schemas/gateway-receipt.schema.json`](../schemas/gateway-receipt.schema.json).

```python
from novafabric.provenance.gateway_receipt import compare_route, parse_gateway_receipt

receipt = parse_gateway_receipt(
    {
        "schema_version": "0.1.0",
        "configured": {"route": "chat-default", "provider": "openai", "model": "gpt-4o-mini"},
        "observations": [{"source": "gateway_response", "model": "gpt-4o"}],
        "usage": [{"source": "provider_response", "unit": "tokens", "input_tokens": 120}],
    }
)
result = compare_route(receipt)
print(result.model.status, result.model.observed)        # mismatch ('gpt-4o',)
print(result.provider.status, result.provider.observed)  # unobserved ()
```

## What the status means

| Status | Meaning |
|---|---|
| `match` | Every report gives the configured value. |
| `mismatch` | The reports agree with each other and differ from the configuration. |
| `conflict` | The reports differ from each other. No one of them is chosen. |
| `unobserved` | Nothing was reported. The value stays unknown. |
| `unconfigured` | Something was reported and nothing was configured to compare it with. |

Comparison is exact: no model alias is resolved.

## Numbers

- Every usage, cost and latency entry names its `source`. Usage and latency name their
  `unit`; a cost names its `currency` and `scope` (`call`, `run` or `aggregate`).
- An absent count is unknown. It is not zero.
- `provider_reported`, `gateway_reported`, `local_estimate`, `allocation` and `external_bill`
  are kept apart. Nothing adds them up or converts an aggregate into a per-call cost.
- A `local_estimate` cost names the pricing it used in `pricing_ref`.

## Limits

- Every value is a claim by its source and none is authenticated. A gateway can report any
  model or provider. `match` means the reports agree with the configuration, not that the
  call was served that way.
- A capsule's model-call record is not proof that a gateway answered. When a call got no
  answer (`status: error`), its `gen_ai.response.model` repeats the requested model, because the
  record schema requires the field. Do not copy it into `observations`: a gateway that was
  down leaves a receipt with none, and the comparison reads `unobserved`.
- There is no field for a prompt, response, header, URL or log tag, and unknown fields are
  refused. Identifiers that look like a secret, URL or e-mail address are refused by the
  library (the JSON Schema alone does not check for secrets or addresses). A personal name
  inside a route or model name is not recognised: choose route names accordingly.

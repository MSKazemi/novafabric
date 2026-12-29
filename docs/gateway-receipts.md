# AI gateway receipts

**Status: experimental.** Library API only; there is no CLI command. NovaFabric does not
observe or talk to a gateway: a receipt exists only when your code reports one. No gateway
product has been tested against it. The shape can change. The record stream is described in
[RFC-0008](rfcs/RFC-0008-gateway-receipt-stream.md), which is proposed and not accepted.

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

## Storing a receipt in a capsule

During a captured run, report what you configured and what you were told:

```python
from novafabric.capture import record

record.gateway_receipt(
    {"route": "chat-default", "provider": "openai", "model": "gpt-4o-mini"},
    observations=[{"source": "gateway_response", "model": "gpt-4o"}],
    usage=[{"source": "provider_response", "unit": "tokens", "input_tokens": 120}],
)
```

Each call adds one line to `gateway_receipts.jsonl` in the run's capsule. The line is a
receipt as the schema has it; `parse_gateway_receipt` reads it back.

- `run_id` is set to the current run. `model_call_id` is stored if you pass it; it is not
  checked against `model-calls.jsonl`.
- What you leave out is absent from the line. A provider or cost nobody reported stays
  unknown.
- A receipt has no content fields, so every capture level stores the same thing. The
  capsule secret scanner covers the file.
- A capsule seal covers the file, so a later change fails verification. The seal does not
  make the reports true.
- A refused receipt is not stored and does not stop your code. It is logged without the
  refused values and counted in `capture-health.json`.
- Outside a captured run the call does nothing.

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

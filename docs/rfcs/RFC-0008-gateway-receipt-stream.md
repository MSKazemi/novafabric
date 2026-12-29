# RFC-0008 — The AI gateway receipt record stream

**Status:** Proposed
**Authors:** @MSKazemi
**Reviewers:** none yet
**Comment window:** not opened
**Related:** [AI gateway receipts](../gateway-receipts.md),
[receipt schema](../../schemas/gateway-receipt.schema.json),
[decisions index](../decisions.md) (ADR-0373)

## Summary

A Run Capsule can hold one more optional record stream, `gateway_receipts.jsonl`. Each line is a
gateway receipt: the route a client was configured to call through an AI gateway, what was reported
about the call, and the source of every number. The workload reports it through
`novafabric.capture.record.gateway_receipt()`. This RFC describes what the code does today and asks
whether that is the stream NovaFabric should keep. The feature is **experimental**.

## Motivation

A model-call record says what the client asked for and what came back to it. Behind a gateway, the
model or provider that answered can differ from the one configured, and a token count or a cost can
come from the provider, the gateway or a local estimate. Without the source written next to the
number, those cannot be told apart later.

## Detailed design

This section describes the current implementation.

### The record

The shape is `schema_version` `0.1.0`, closed (an unknown field is refused).

| Field | Meaning |
|---|---|
| `schema_version` | `0.1.0`. Set by the recorder. |
| `run_id` | Set by the recorder to the current run. A receipt that names another run is refused. |
| `model_call_id` | Optional. Stored as given; it is not checked against `model-calls.jsonl`. |
| `configured` | `route` (required), `gateway`, `gateway_version`, `provider`, `model`. |
| `observations` | `source`, and `provider` or `model` or both. |
| `usage` | `source`, `unit` (`tokens`), and at least one of the input, output, total and cached counts. |
| `cost` | `source`, `amount` (a decimal string), `currency`, `scope` (`call`, `run`, `aggregate`), `pricing_ref` (required for a local estimate). |
| `latency` | `source`, `unit` (`ms`), `value`. |

A source of a route or a latency is `provider_response`, `gateway_response`, `gateway_trace` or
`gateway_log`. A usage count can also be a `local_estimate`. A cost source is `provider_reported`,
`gateway_reported`, `local_estimate`, `allocation` or `external_bill`. Each list holds at most 32
entries and each identifier at most 200 characters.

What nobody reported is absent from the line. No value is filled in from the configuration or from a
model name, and no amounts or counts are added up.

### Writing

- `record.gateway_receipt(configured, observations=, usage=, cost=, latency=, model_call_id=)` adds
  one line during a captured run. Outside a captured run it does nothing.
- Recording never raises into the workload. A refused receipt is logged without its values and
  counted as a dropped event in `capture-health.json`.
- There is no prompt, response, header, URL or tag field. An identifier that looks like a secret, a
  URL or an e-mail address is refused. A personal name inside a route name is not recognised.
- The line is stored the same under every content policy, because the shape has no content. The
  capsule secret scanner and configured masking rules cover the file.
- A capsule seal covers the file. The seal shows that the file did not change; it does not show that
  the reports are true.
- The number of receipts in one run is not limited.

### Reading

`novafabric.provenance.gateway_receipt.parse_gateway_receipt` reads a line, and `compare_route` puts
the configured provider and model beside the reported ones as `match`, `mismatch`, `conflict`,
`unobserved` or `unconfigured`. The comparison is exact.

**Nothing else reads the stream today.** No `nova` command, server route or dashboard view shows it,
and replay and diff do not look at it. NovaFabric does not observe or contact a gateway, and no
gateway product has been tested against this.

## Drawbacks

- Every value is a claim by its source and none is authenticated.
- The receipt depends on the workload calling the function; a gateway used without it leaves no
  receipt, and an absent file says nothing about whether a gateway was used.
- Without a reader in the CLI or the dashboard, the stream is useful only to code.
- The schema is published in the repository `schemas/` directory and is not packaged with the wheel.

## Alternatives considered

- **More fields on the model-call record.** It holds one value for the model and one for the usage.
  A gateway call can have several reports that disagree, each with its own source.
- **Reading the gateway's own logs or traces.** That needs a client for each gateway product and a
  credential for it. It can be added later as a producer of the same record.
- **Free-form tags.** They would carry content and personal data, which the closed shape excludes.

## Prior art

AI gateways commonly report a route, a served model and token usage in their responses and traces.
No gateway's format was adopted here, and none was verified for this RFC.

## Unresolved questions

- Should `nova` and the dashboard show receipts and the route comparison, and where?
- Should the number of receipts per run be limited?
- Should `model_call_id` be checked against the run's model calls?
- Which gateway, if any, gets a tested producer?

## Adoption / migration plan

The stream is additive and optional. A capsule without it is unchanged, and no stored capsule needs
migration. While the schema is experimental its shape can change; a change would use a new
`schema_version`.

## Security and threat-model impact

The stream adds workload-reported identifiers and numbers to the capsule. It opens no network
connection and needs no credential. The main risks are a sensitive value written as an identifier
(partly checked, see above) and a reader taking a gateway's claim as proof of which model served a
call.

## Decision log

| Date | Author | Note |
|---|---|---|
| 2026-12-29 | @MSKazemi | Initial draft, describing the implemented experimental stream. |

# Standards evidence matrix

This page maps ten claims from [Standards and specifications](standards-conformance.md) to
the code, the test and the limit behind each one.

| Pinned to | Value |
|---|---|
| Check date | 2026-12-08 |
| Product commit | `a5aced25` (package version `0.110.0` in `pyproject.toml`, which can be ahead of the last release) |
| Method | Read the cited source files and ran the listed tests locally. No network lookup of any specification. |

> **This is not a certification.** It is a record of what one local check observed. It is not
> an audit, a conformance assessment, an interoperability result, or an endorsement by any
> standards body. Editions are the ones this repository states; none was checked against the
> publisher.

## How to read the verdicts

| Verdict | Meaning here |
|---|---|
| `reproduced` | The listed NovaFabric tests were run at the pinned commit and passed. It says nothing about interoperability: see the "Independent check" column. |
| `supported-by-docs-not-independently-tested` | Stated in the docs; no test was run for it. |
| `experimental` | The surface is labelled experimental. Its tests passed unless the row says otherwise. |
| `mismatch` | On the check date, the wording of the claim page did not match the code. |
| `not-applicable` | The claim has nothing to test. |
| `version-needs-review` | The edition the repository states, or omits, needs a check against the publisher. |

## Signatures and time: what they do not prove

- **Signer identity is established only by a key you pin**: a public key (`nova verify-envelope
  --key`) or a CA bundle (`nova verify --ca-bundle`) that you obtained separately. A `keyid`,
  a certificate carried inside the artefact, and manifest metadata are not proof of identity.
- **Manifest timestamps and signer fields are not proof of time or identity.** They are values
  the producer wrote, even when a signature shows they have not changed since.
- **An RFC 3161 token is not by itself a qualified timestamp.** Its time is not trusted until the
  timestamp authority is anchored to a CA you chose (`nova verify --tsa-ca-bundle`), and
  anchoring does not give the token any legal status.

## Matrix

In the "Independent check" column, "none" means that no parser or verifier from outside
NovaFabric was run against the output in this check.

| # | Claim | Edition or profile, as the repository states it | Maturity | Module or CLI, and output | Tests run | Independent check | Verdict | Limitation |
|---|---|---|---|---|---|---|---|---|
| 1 | DSSE / in-toto evidence signatures | DSSE v1; in-toto Statement v1 (vendored schema); ECDSA P-256 or Ed25519 | works today (Evidence Bundles); experimental (capsule seals) | `src/novafabric/evidence/bundle.py` (Ed25519), `src/novafabric/trust/novaseal/envelope.py`; `nova verify`, `nova verify-envelope`. Output: DSSE envelopes in Evidence Bundles and, when sealing is configured, capsule seals | `tests/seal/test_dsse_pae_spec.py`, `tests/envelopes/test_dsse.py`, `tests/envelopes/test_intoto.py`, `tests/envelopes/test_schema_conformance.py`, `tests/cli/test_verify_envelope_cli.py` | Evidence Bundle envelopes (Ed25519): `openssl` and `securesystemslib`, see [the bundle check](#independent-check-of-a-complete-evidence-bundle). Capsule seals: none | `reproduced` | `nova verify-envelope` accepts Ed25519 keys only. No `cosign` or `in-toto` run; acceptance of capsule seals by third-party tools is untested |
| 2 | RFC 3161 optional timestamp and TSA trust chain | RFC 3161 Time-Stamp Protocol | experimental (opt-in with `tsa_url`, part of capsule sealing) | `src/novafabric/trust/novaseal/timestamp.py`, `tsa_token.py`, `tsa_trust.py`; `nova verify --tsa-ca-bundle`. Output: timestamp token beside the seal | `tests/seal/test_tsa_token.py`, `tests/seal/test_tsa_trust_chain.py`, `tests/seal/test_timestamp_trust.py`, `tests/seal/test_cli_verify_tsa.py`, `tests/seal/test_tsa_opt_in.py` | none. One test input is a recorded response from a public TSA (`tests/fixtures/rfc3161/`); no outside verifier was run | `reproduced` | Without a TSA CA bundle the result is reported as unanchored and the time is not trusted. No live TSA was contacted. CRL caching was not checked. Not a qualified timestamp |
| 3 | RFC 8785 canonicalization | RFC 8785 JSON Canonicalization Scheme, **promotion proposal envelope and Acta receipt payload only** | experimental | `src/novafabric/promote/predicates.py`, `verifier.py`; `nova seal propose` / `nova seal approve`. Output: `proposal_digest` in the approval attestation. Not part of this check: `src/novafabric/envelopes/acta.py`, the Ed25519 signature of an [Acta receipt](acta-receipts.md) | `tests/trust/test_canonicalization_invariants.py`, `tests/promote/test_verifier.py` | none. The producer and the tests use the same `jcs` library | `mismatch` | The claim page named a `nova promote` approval attestation (corrected 2026-12-24); `nova promote approve` writes no `proposal_digest`. It also said that no other digest uses RFC 8785, but Acta receipts are signed over RFC 8785 bytes (corrected 2026-12-24). Other signed or hashed JSON is **not** RFC 8785 |
| 4 | Merkle inclusion proofs and legacy roots | RFC 6962 / RFC 9162 tree hash (root v2); legacy v1 | experimental | `src/novafabric/trust/novaseal/merkle.py`; `nova merkle-tree <tree.json>`. Output: log entry with `root_version` and inclusion proof | `tests/seal/test_root_versions.py`, `tests/trust/test_merkle_construction_boundary.py`, `tests/test_merkle_view.py` | none. Root v2 is compared with a second NovaFabric implementation (`src/novafabric/evidence/merkle.py`) | `reproduced` | Logs created before root v2 stay v1: odd levels duplicate the last node, so a v1 root does not commit to the tree size and a record without `root_version` is read as v1. `nova merkle-tree` renders the document you give it |
| 5 | JSON Schema validation and version skew | JSON Schema draft 2020-12 | works today | `src/novafabric/cli/validate.py`, `src/novafabric/schemas/`; `nova validate`. Output: pass or fail with messages | `tests/packaging_metadata/test_site_schemas_match_packaged.py`, `tests/capture/test_partial_capture_never_validates.py`, `tests/test_golden_capsule_compat.py` | none. `nova validate` calls the third-party `jsonschema` library; no second validator was run | `mismatch` | The claim page named `schemas/run-capsule.schema.json` (corrected 2026-12-24). That file is the v1.0 target, **not in force**, and requires `schema_version` 1.x. The schema in force is `src/novafabric/schemas/run-capsule.schema.json` (producers write 0.1.0). `nova validate` does not schema-check every emitted file, for example model-call records |
| 6 | OpenTelemetry GenAI capture and export | GenAI semantic conventions; capture records carry `semconv_version` 1.30.0; mapping version 1.0.0 | works today | `src/novafabric/capture/hooks/_otel_genai.py`, `src/novafabric/otel/genai_emitter.py`; `nova capture --emit-otel-genai`. Output: `model-calls.jsonl`, `otel-genai-spans.json` | `tests/test_capture_otel_genai.py`, `tests/otel/test_genai_emitter.py`, `tests/capture/test_otel_genai_spans_sealed.py` | none. No OpenTelemetry collector or SDK read the output | `version-needs-review` | The claim page states no convention version. The code uses `gen_ai.system` and labels LLM client spans "stable"; neither was checked against the current conventions |
| 7 | OpenLineage export | RunEvent schema 2-0-2, with the facet versions named in the module | works today | `src/novafabric/lineage/_openlineage.py`; `nova lineage emit-openlineage`. Output: a START run event, then COMPLETE or FAIL (a non-zero exit, or a `status` of `failure`, `partial` or `aborted`; from `status` alone when the capsule has no exit code; OTHER when it has neither). A capsule with no command is named after its `capture_mode`. A lineage line that cannot be read is counted in a warning | `tests/test_openlineage_emitter.py`, `tests/test_openlineage_lineage_lines.py`, `tests/test_cli_lineage_openlineage.py` | none. No schema validation by an OpenLineage tool and no Marquez ingest | `mismatch` | The claim page said "run/job/dataset events" (corrected 2026-12-24). Only run events are emitted; job and datasets appear inside them, and there is no standalone job or dataset event |
| 8a | W3C PROV export | PROV-JSON and PROV-N | works today | `src/novafabric/compliance/export/prov_json.py`, `prov_n.py`; `nova lineage export-prov`. Output: PROV-JSON or PROV-N document | `tests/compliance/export/test_prov_json.py`, `tests/compliance/export/test_prov_n.py` | none. No PROV library parsed the output | `reproduced` | The documents are written by NovaFabric's own serializer; tests check expected keys and statements, not full conformance |
| 8b | PROV-O (RDF), a separate surface | PROV-O, validated with NovaFabric's SHACL shapes | experimental | `src/novafabric/kg/spkg/provo_mapping.py`; `nova kg build-provenance` (`novafabric[spkg]`). Output: RDF graph, for example Turtle | `tests/kg/test_spkg_provo_mapping.py`, `tests/cli/test_kg_build_provenance.py` | none. The tests use the same RDF library as the producer | `experimental` | The shapes are NovaFabric's own; passing them is not W3C conformance |
| 9 | Model Context Protocol conformance | Capture vectors and Server Card: protocol 2026-07-28. Evidence server: accepts 2026-07-28 (no handshake) and, by handshake, 2025-11-25, 2025-06-18, 2025-03-26 | experimental | `src/novafabric/mcp/`; `nova mcp conformance <vectors-dir>`. Output: per-vector results | `tests/mcp_conformance/`, `tests/mcp_evidence_server/test_conformance_gate.py`, `test_protocol.py`, `test_modern_protocol.py`, `test_stdio_transport.py`, `tests/test_mcp_proxy.py`, `tests/test_mcp_proxy_http.py` | The official MCP Python client is used by `test_stdio_transport.py`, against the evidence server only. The MCP Inspector smoke (`tests/mcp_inspector/`) and the 2026-07-28 client test (`test_modern_client.py`) were **not** run | `experimental` | The vectors are NovaFabric's own, not an official MCP conformance suite. The command needs the vectors directory, which the claim page omits. Protocol versions need review against the publisher |
| 10 | Retention and AI governance exporters | As named on the claim page; no edition checked | experimental | `src/novafabric/compliance/export/`; `nova export-retention`, `nova export-compliance`. Output: documents marked from captured facts | `tests/test_finance_retention.py`, `tests/test_cli_export_retention.py`, `tests/compliance/test_euaiact.py`, `tests/compliance/export/test_euaiact_art12.py`, `tests/compliance/export/test_gpai53.py`, `tests/cli/test_export_compliance.py` | none | `experimental` | **Evidence, not a compliance verdict.** The tests check what the exporter writes, not whether any obligation is met. Other exporters on the claim page were not run |

## Independent check of a complete Evidence Bundle

*Status: works today, as a repository test. Checked 2026-12-23; it is newer than the pinned
commit above.*

`tests/evidence/test_bundle_independent_verify.py` builds one synthetic, model-free,
single-run bundle and checks it without NovaFabric's verifier. The answer to "can stock
tools verify a whole bundle?" is **no, only parts of it**.

| Check | What performs it |
|---|---|
| Listed files match their digests | `sha256sum --check` on a list taken from `manifest.json` with a few lines of code |
| Ed25519 signatures on every DSSE envelope | `openssl pkeyutl` (the signed bytes are built from the DSSE specification) and, separately, `securesystemslib` |
| Signer is the expected one | `openssl` and `sha256sum` over **every** certificate, compared with a pin obtained outside the bundle |
| `manifest_hash`, members list, `manifest_core_sha256`, statement subjects | `jq` and `sha256sum` do the hashing, but knowing what to hash is NovaFabric's recipe |
| No file outside the manifest's list | custom comparison |
| Capsule root (Merkle tree) | **custom code; no stock tool computes it** |

[Check an Evidence Bundle without NovaFabric](verify-a-bundle-with-stock-tools.md) gives a
recipient copyable commands that also check the capsule seal's signature and file digests, the
custody signature and, given the authority's certificate, RFC 3161 tokens. The test file runs them
as printed, on two bundles written by released wheels (v0.122.0, and v0.106.0, which they report
as not checkable) and on altered copies. The table above is about the file's own checks.

What the result does and does not show:

- **Stock checks alone accept some altered bundles.** A file added to the archive, or a manifest
  edited with its hash recomputed, passes `sha256sum` and every signature check. Only the
  recipe checks reject them.
- **Check every certificate against your pin, not one.** An envelope re-signed with another key
  verifies against the certificate beside it.
- **Releases up to v0.122.0 leave two rules out of the bundle's README recipe:** the producer
  writes non-ASCII text as `\uXXXX` (use `jq -a`; raw UTF-8 gives a different
  `manifest_hash`), and every certificate, not one, must match your pin. The recipe now says both;
  a bundle already exported keeps its old text.
- **Nothing signs the members statement's own entries in `manifest.json`** (one each in
  `attestations[]` and `signatures[]`, three in `artifacts[]`). `nova verify` and the page
  recompute them or compare them with the signed entries of the same key, and fail on any other
  field or value. One gap is left: `signed_at` replaced by another UTC time still verifies, and no
  command shows it. The key comparison is not affected.
- **Not checked by the table's checks:** capsule `.seal/` signatures and transparency-log proofs,
  RFC 3161 timestamps, capsule-set bundles, energy receipts, bundles from earlier releases, unknown
  schema versions, archive-layout tricks that `nova verify` refuses (only duplicate names and
  truncation are tried), and whether the capture is complete or true. No `cosign` or `in-toto`
  tool was run.
- **Not an outside audit.** The test was written in this repository, from the recipe the
  producer ships, and runs where NovaFabric is installed. It does not import the verifier,
  but a flaw in the recipe itself would pass.

## When to redo this check

Redo the affected rows, and update the date and commit, when any of these happens:

- a release is cut;
- [Standards and specifications](standards-conformance.md) changes;
- a cited module, schema or test changes;
- a stated edition or protocol version changes, in this repository or by its publisher.

# Standards evidence matrix

This page maps ten claims from [Standards and specifications](standards-conformance.md) to
the code, the test and the limit behind each one.

| Pinned to | Value |
|---|---|
| Matrix version | 3 ([history](#matrix-history)) |
| Check date | 2026-12-26 |
| Product commit | `78fd25bcc48` (package version `0.123.0` in `pyproject.toml`, never published; the last release on the check date is v0.122.0) |
| Method | Read the cited source files. Ran the listed tests on a Linux VM. Opened the publishers' pages for the identifiers and links in [What each row claims](#what-each-row-claims). |

> **This is not a certification.** It is a record of what one check by the project itself observed. It is not
> an audit, a conformance assessment, an interoperability result, or an endorsement by any
> standards body. The publishers' pages were opened to check names, editions, kinds and links,
> not to compare NovaFabric with the text of any specification clause by clause.

## How to read the verdicts

| Verdict | Meaning here |
|---|---|
| `reproduced` | The listed NovaFabric tests were run at the pinned commit and passed. It says nothing about interoperability: see the "Independent check" column. |
| `supported-by-docs-not-independently-tested` | Stated in the docs; no test was run for it. |
| `experimental` | The surface is labelled experimental. Its tests passed unless the row says otherwise. |
| `mismatch` | On the check date, the wording of the claim page did not match the code. |
| `not-applicable` | The claim has nothing to test. |
| `version-needs-review` | The edition the repository uses has been replaced, or needs a check against the publisher. |

## What each row claims

"Kind" says what the document is, so that a law is not read as a standard, or a community
specification as an official one. Links were opened on 2026-12-26; the amending Regulation (EU) 2026/1744 was opened on
2026-12-31.

| # | Edition or profile | Kind | Scope of the claim | Official source |
|---|---|---|---|---|
| 1 | DSSE v1.0.0; in-toto Statement v1 (vendored schema) | community specifications | Evidence Bundles and, when sealing is configured, capsule seals. Capsule seals made through v0.102.x use an older non-standard signing encoding that only NovaFabric verifies | [DSSE](https://github.com/secure-systems-lab/dsse/blob/v1.0.0/protocol.md), [in-toto Statement v1](https://github.com/in-toto/attestation/blob/v1.2.0/spec/v1/statement.md) |
| 2 | RFC 3161, with the RFC 5816 `ESSCertIDv2` update | IETF Proposed Standard (both) | An optional timestamp token on a capsule seal, and its check against a CA bundle you supply | [RFC 3161](https://www.rfc-editor.org/info/rfc3161), [RFC 5816](https://www.rfc-editor.org/info/rfc5816) |
| 3 | RFC 8785 | IETF Informational RFC, not an Internet Standard | The promotion proposal envelope and the Acta receipt payload. No other signed or hashed JSON | [RFC 8785](https://www.rfc-editor.org/info/rfc8785) |
| 4 | RFC 9162 §2.1, which obsoletes RFC 6962 (same tree hash) | IETF Experimental RFCs | The tree hash and inclusion proof of the NovaSeal log (root v2). Not the Certificate Transparency protocol | [RFC 9162](https://www.rfc-editor.org/info/rfc9162), [RFC 6962](https://www.rfc-editor.org/info/rfc6962) |
| 5 | JSON Schema draft 2020-12 | community specification (not an IETF or ISO standard) | The files that `nova validate` checks against the packaged schemas | [Draft 2020-12](https://json-schema.org/draft/2020-12) |
| 6 | OpenTelemetry semantic conventions v1.30.0, GenAI spans; NovaFabric mapping 1.0.0 | community specification; these conventions were marked experimental in v1.30.0 | NovaFabric's own JSON files with these attribute names. Not OTLP on the wire | [v1.30.0 GenAI spans](https://github.com/open-telemetry/semantic-conventions/blob/v1.30.0/docs/gen-ai/gen-ai-spans.md) |
| 7 | OpenLineage `RunEvent` 2-0-2; facets `NominalTimeRunFacet` 1-0-0, `ParentRunFacet` 1-0-0, `JobTypeJobFacet` 2-0-2 | community specification | Run events. No standalone job or dataset event | [Core schema 2-0-2](https://openlineage.io/spec/2-0-2/OpenLineage.json) |
| 8a | PROV-JSON (2013-04-24); PROV-N (2013-04-30) | PROV-JSON: W3C Member Submission, not a standard. PROV-N: W3C Recommendation | The relations NovaFabric writes: `entity`, `activity`, `wasGeneratedBy`, `used`, `wasDerivedFrom` | [PROV-JSON](https://www.w3.org/submissions/prov-json/), [PROV-N](https://www.w3.org/TR/2013/REC-prov-n-20130430/) |
| 8b | PROV-O (2013-04-30) | W3C Recommendation | The RDF graph of `nova kg build-provenance`, checked with NovaFabric's own shapes | [PROV-O](https://www.w3.org/TR/2013/REC-prov-o-20130430/) |
| 9 | MCP revision 2026-07-28; by handshake 2025-11-25, 2025-06-18, 2025-03-26 | open protocol specification | NovaFabric's own vectors, the Server Card and the methods the evidence server implements | [MCP 2026-07-28](https://modelcontextprotocol.io/specification/2026-07-28) |
| 10a | 17 CFR 240.17a-4; Directive 2014/65/EU Art. 16(6) with Delegated Regulation (EU) 2017/565 Art. 72 | law and binding rules (US, EU) | `nova export-retention`: a report of recorded retention facts. Not a compliance determination | [17 CFR 240.17a-4](https://www.govinfo.gov/link/cfr/17/240?sectionnum=17a-4), [2014/65/EU](https://eur-lex.europa.eu/eli/dir/2014/65/oj), [2017/565](https://eur-lex.europa.eu/eli/reg_del/2017/565/oj) |
| 10b | Regulation (EU) 2024/1689 (AI Act), as amended by Regulation (EU) 2026/1744 | law (EU regulation) | Records and documents built from captured facts. Not a compliance determination | [2024/1689](https://eur-lex.europa.eu/eli/reg/2024/1689/oj), [2026/1744](https://eur-lex.europa.eu/eli/reg/2026/1744/oj) |
| 10c | ISO/IEC 42001:2023; NIST AI RMF 1.0 (NIST AI 100-1) | ISO/IEC: international standard, paid text. NIST: voluntary guidance | An evidence list for a control catalogue you supply, and a report mapped from capsule facts. No ISO text is shipped or was read | [ISO/IEC 42001](https://www.iso.org/standard/42001) (the publisher's page refuses automated checks and was not opened), [NIST AI 100-1](https://doi.org/10.6028/NIST.AI.100-1) |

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

| # | Claim | Maturity | Module or CLI, and output | Tests run | Independent check | Verdict | Limitation |
|---|---|---|---|---|---|---|---|
| 1 | DSSE / in-toto evidence signatures | works today (Evidence Bundles); experimental (capsule seals) | `src/novafabric/evidence/bundle.py` (Ed25519), `src/novafabric/trust/novaseal/envelope.py`; `nova verify`, `nova verify-envelope`. Output: DSSE envelopes in Evidence Bundles and, when sealing is configured, capsule seals | `tests/seal/test_dsse_pae_spec.py`, `tests/envelopes/test_dsse.py`, `tests/envelopes/test_intoto.py`, `tests/envelopes/test_schema_conformance.py`, `tests/cli/test_verify_envelope_cli.py`, `tests/evidence/test_bundle_independent_verify.py` | Evidence Bundle envelopes (Ed25519): `openssl` and `securesystemslib`. The capsule seal envelope (ECDSA P-256) of one released bundle: `securesystemslib`, under a CA kept outside the bundle. See [the bundle check](#independent-check-of-a-complete-evidence-bundle) | `reproduced` | `nova verify-envelope` accepts Ed25519 keys only. No `cosign` or `in-toto` run; of the third-party tools only `securesystemslib` read a capsule seal |
| 2 | RFC 3161 optional timestamp and TSA trust chain | experimental (opt-in with `tsa_url`, part of capsule sealing) | `src/novafabric/trust/novaseal/timestamp.py`, `tsa_token.py`, `tsa_trust.py`; `nova verify --tsa-ca-bundle`. Output: timestamp token beside the seal | `tests/seal/test_tsa_token.py`, `tests/seal/test_tsa_trust_chain.py`, `tests/seal/test_timestamp_trust.py`, `tests/seal/test_cli_verify_tsa.py`, `tests/seal/test_tsa_opt_in.py` | none. One test input is a recorded response from a public TSA (`tests/fixtures/rfc3161/`); no outside verifier was run | `reproduced` | Without a TSA CA bundle the result is reported as unanchored and the time is not trusted. No live TSA was contacted. CRL caching was not checked. Not a qualified timestamp |
| 3 | RFC 8785 canonicalization | experimental | `src/novafabric/promote/predicates.py`, `verifier.py`; `nova seal propose` / `nova seal approve`. Output: `proposal_digest` in the approval attestation. Not part of this check: `src/novafabric/envelopes/acta.py`, the Ed25519 signature of an [Acta receipt](acta-receipts.md) | `tests/trust/test_canonicalization_invariants.py`, `tests/promote/test_verifier.py` | none. The producer and the tests use the same `jcs` library | `reproduced` | Only these two places use it; other signed or hashed JSON is **not** RFC 8785. `nova promote approve` writes no `proposal_digest`. The claim page was wrong on both points until 2026-12-24 |
| 4 | Merkle inclusion proofs and legacy roots | experimental | `src/novafabric/trust/novaseal/merkle.py`; `nova merkle-tree <tree.json>`. Output: log entry with `root_version` and inclusion proof | `tests/seal/test_root_versions.py`, `tests/trust/test_merkle_construction_boundary.py`, `tests/test_merkle_view.py` | none. Root v2 is compared with a second NovaFabric implementation (`src/novafabric/evidence/merkle.py`) | `reproduced` | Logs created before root v2 stay v1: odd levels duplicate the last node, so a v1 root does not commit to the tree size and a record without `root_version` is read as v1. `nova merkle-tree` renders the document you give it |
| 5 | JSON Schema validation and version skew | works today | `src/novafabric/cli/validate.py`, `src/novafabric/schemas/`; `nova validate`. Output: pass or fail with messages | `tests/packaging_metadata/test_site_schemas_match_packaged.py`, `tests/capture/test_partial_capture_never_validates.py`, `tests/test_golden_capsule_compat.py` | none. `nova validate` calls the third-party `jsonschema` library; no second validator was run | `reproduced` | `nova validate` does not schema-check every emitted file, for example model-call records. `schemas/run-capsule.schema.json` is the v1.0 target and **not in force**; the schema in force is `src/novafabric/schemas/run-capsule.schema.json` (producers write 0.1.0) |
| 6 | OpenTelemetry GenAI capture and export | works today | `src/novafabric/capture/hooks/_otel_genai.py`, `src/novafabric/otel/genai_emitter.py`; `nova capture --emit-otel-genai`. Output: `model-calls.jsonl`, `otel-genai-spans.json` | `tests/test_capture_otel_genai.py`, `tests/otel/test_genai_emitter.py`, `tests/capture/test_otel_genai_spans_sealed.py` | none. No OpenTelemetry collector or SDK read the output | `version-needs-review` | The current conventions replace `gen_ai.system`, which NovaFabric writes, with `gen_ai.provider.name`, and have moved to a separate repository. The emitter labels its LLM client spans "stable", while the convention it pins was experimental |
| 7 | OpenLineage export | works today | `src/novafabric/lineage/_openlineage.py`; `nova lineage emit-openlineage`. Output: a START run event, then COMPLETE or FAIL (a non-zero exit, or a `status` of `failure`, `partial` or `aborted`; from `status` alone when the capsule has no exit code; OTHER when it has neither). A capsule with no command is named after its `capture_mode`. A lineage line that cannot be read is counted in a warning | `tests/test_openlineage_emitter.py`, `tests/test_openlineage_lineage_lines.py`, `tests/test_cli_lineage_openlineage.py` | none. No schema validation by an OpenLineage tool and no Marquez ingest | `reproduced` | Only run events are emitted; job and datasets appear inside them. The claim page said "run/job/dataset events" until 2026-12-24 |
| 8a | W3C PROV export | works today | `src/novafabric/compliance/export/prov_json.py`, `prov_n.py`; `nova lineage export-prov`. Output: PROV-JSON or PROV-N document | `tests/compliance/export/test_prov_json.py`, `tests/compliance/export/test_prov_n.py`, `tests/compliance/export/test_prov_n_grammar.py` (added after the pinned commit) | none. No PROV library parsed the output | `reproduced` | Both serializers are NovaFabric's own. The PROV-N grammar check is NovaFabric's own transcription of the [productions](https://www.w3.org/TR/2013/REC-prov-n-20130430/#prod-generationExpression) the export uses; PROV-JSON tests check expected keys and statements, not full conformance. Up to and including v0.122.0, PROV-N `wasGeneratedBy` and `used` lines did not follow the grammar |
| 8b | PROV-O (RDF), a separate surface | experimental | `src/novafabric/kg/spkg/provo_mapping.py`; `nova kg build-provenance` (`novafabric[spkg]`). Output: RDF graph, for example Turtle | `tests/kg/test_spkg_provo_mapping.py`, `tests/cli/test_kg_build_provenance.py` | none. The tests use the same RDF library as the producer | `experimental` | The shapes are NovaFabric's own; passing them is not W3C conformance |
| 9 | Model Context Protocol conformance | experimental | `src/novafabric/mcp/`; `nova mcp conformance <vectors-dir>`. Output: per-vector results | `tests/mcp_conformance/`, `tests/mcp_evidence_server/test_conformance_gate.py`, `test_protocol.py`, `test_modern_protocol.py`, `test_stdio_transport.py`, `tests/test_mcp_proxy.py`, `tests/test_mcp_proxy_http.py` | The official MCP Python client is used by `test_stdio_transport.py`, against the evidence server only. The MCP Inspector smoke (`tests/mcp_inspector/`) and the 2026-07-28 client test (`test_modern_client.py`) were **not** run | `experimental` | The vectors are NovaFabric's own, not an official MCP conformance suite. The command needs the vectors directory, which the claim page omits. The revisions were not compared with the specification text |
| 10 | Retention and AI governance exporters | experimental | `src/novafabric/compliance/export/`; `nova export-retention`, `nova export-compliance`. Output: documents marked from captured facts | `tests/test_finance_retention.py`, `tests/test_cli_export_retention.py`, `tests/compliance/test_euaiact.py`, `tests/compliance/export/test_euaiact_art12.py`, `tests/compliance/export/test_gpai53.py`, `tests/cli/test_export_compliance.py` | none | `experimental` | **Evidence, not a compliance verdict.** The tests check what the exporter writes, not whether any obligation is met. Other exporters on the claim page were not run |

## Independent check of a complete Evidence Bundle

*Status: works today, as a repository test. First checked 2026-12-23.*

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
| Capsule seal envelope of a released bundle (ECDSA P-256), under a CA kept outside it | `securesystemslib` |

### Reproduced outside the repository

On 2026-12-31 the bundle that the v0.122.0 wheel wrote (`tests/fixtures/golden-bundle/v0.122.0`,
`bundle.zip` sha256 `3a9bd64018c66ca4…`) was checked in a folder outside the repository, with an
empty environment and NovaFabric not installed (OpenSSL 3.0.13, Python 3.12.3):

- the two scripts printed on [the stock-tools page](verify-a-bundle-with-stock-tools.md) exited 0,
  with the seal CA and the timestamp authority CA kept outside the bundle;
- `securesystemslib` 1.5.1, with its packages installed from pinned hashes (`uv.lock`), verified the
  four bundle envelopes and the capsule seal envelope, and refused each of them with one payload
  byte flipped, another payload type, the signatures removed, or another key.

This was run by the project itself. It covers one bundle of one release.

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
- **Not checked by the table's checks:** capsule `.seal/` transparency-log proofs,
  RFC 3161 timestamps, capsule-set bundles, energy receipts, bundles from earlier releases, unknown
  schema versions, archive-layout tricks that `nova verify` refuses (only duplicate names and
  truncation are tried), and whether the capture is complete or true. No `cosign` or `in-toto`
  tool was run.
- **Not an outside audit.** The test was written in this repository, from the recipe the
  producer ships, and runs where NovaFabric is installed. It does not import the verifier,
  but a flaw in the recipe itself would pass.

## What the negative tests show

A check that reports a false "verified" blocks a release. This table names, per row, a test for
each way the input can be bad. **Altered** is a changed or invalid input, **absent** is one without
the signature, seal or token, **missing** is a file or record that is not there, and **unknown** is
something the check cannot decide. "No verdict" means that the surface reports nothing as verified,
so there is no false "verified" to give; its cells name what it does with bad input instead.

| # | Altered or invalid | Absent or unsigned | Missing | Unknown |
|---|---|---|---|---|
| 1 | `tests/envelopes/test_dsse.py::test_tampered_payload_fails_verification` | `tests/cli/test_verify_envelope_cli.py::test_malformed_envelope_fails_cleanly` (no signatures) | `tests/evidence/test_bundle_independent_verify.py::test_no_file_of_the_golden_bundle_can_be_changed_or_removed` | `tests/evidence/test_bundle_independent_verify.py::test_without_a_pin_the_signer_is_unanchored` |
| 2 | `tests/seal/test_tsa_trust_chain.py::test_digest_mismatch_fails` | `tests/seal/test_cli_verify_tsa.py::test_missing_token_without_tsa_anchors_stays_soft` | `tests/seal/test_cli_verify_tsa.py::test_missing_token_fails_when_tsa_anchors_given` | `tests/seal/test_timestamp_trust.py::test_human_output_does_not_print_ok_for_an_unanchored_time` |
| 3 | `tests/promote/test_predicates.py::test_verify_tampered_signature_raises` | `tests/promote/test_predicates.py::test_verify_no_signatures_raises` | `tests/promote/test_verifier.py::test_verify_missing_approval` | `tests/promote/test_verifier.py::test_verify_unknown_policy_version_exits_3` |
| 4 | `tests/seal/test_root_versions.py::test_v2_invalid_golden_log_entries_fail` | `tests/test_merkle_view.py::test_unsealed_when_no_sealed_root` | `tests/test_merkle_view.py::test_sealed_root_without_leaves_is_refused` | `tests/seal/test_root_versions.py::test_verify_root_without_size_is_refused` |
| 5 | `tests/test_cli_run_validate.py::test_validate_capsule_with_invalid_lineage_jsonl_fails` | not applicable: nothing is signed | `tests/test_cli_run_validate.py::test_validate_capsule_dir_missing_file` | `tests/test_cli_validate_schemas.py::test_validate_schemas_unresolved_ref_is_visible_not_fatal` |
| 6 | No verdict | not applicable | `tests/otel/test_genai_emitter.py::test_missing_files_yield_only_agent_span` | `tests/otel/test_genai_emitter.py::test_success_and_unknown_outcomes_set_no_status` |
| 7 | No verdict. `tests/test_openlineage_lineage_lines.py::test_a_line_that_cannot_be_read_is_counted_and_the_others_kept` | not applicable | `tests/test_cli_lineage_openlineage.py::test_emit_openlineage_skips_capsule_without_lineage_jsonl` | no test found |
| 8a | No verdict. `tests/compliance/export/test_prov_json.py::TestCapturedEdges::test_unreadable_lines_add_no_relation` | not applicable | `tests/compliance/export/test_prov_json.py::TestExportProvJsonCli::test_missing_capsule_exits_1` | no test found |
| 8b | `tests/cli/test_kg_build_provenance.py::test_invalid_provenance_exits_1` | not applicable | `tests/kg/test_spkg_provo_mapping.py::test_missing_capsule_run_id_fails_shacl` | `tests/kg/test_spkg_provo_mapping.py::test_unknown_edge_type_falls_back_to_nf_relatedto` |
| 9 | `tests/cli/test_mcp_conformance_bad_vectors.py::test_malformed_vector_fails` | not applicable | `tests/cli/test_mcp_conformance_bad_vectors.py::test_a_folder_with_no_vectors_is_an_error` | `tests/cli/test_mcp_conformance_bad_vectors.py::test_vector_that_asserts_nothing_fails` |
| 10 | `tests/docs/test_standards_broken_seal_claims.py::test_refused_with_nothing_written` | `tests/cli/test_export_compliance.py::test_iso42001_unsealed_capsule_stays_distinctly_unsigned` | `tests/test_finance_retention.py::test_timestamp_absent_is_missing_with_reason` | `tests/compliance/export/test_euaiact_art12.py::TestArt12Exporter::test_period_of_use_needs_readable_timestamps` |

## When to redo this check

Redo the affected rows, raise the matrix version, and add a line to the history when any of
these happens:

- **a release** is cut;
- **a standard, specification or law** in a row changes, is replaced or is withdrawn, or a
  publisher link stops resolving;
- **a security incident or advisory** touches signing, verification, capture, redaction,
  retention or a cited module. Until the affected rows are checked again, do not rely on their
  verdict;
- [Standards and specifications](standards-conformance.md) changes;
- a cited module, schema or test changes.

This applies to the maintainer who makes the change or the release.

## Matrix history

| Version | Date | Product commit | What changed |
|---|---|---|---|
| 1 | 2026-12-08 | `a5aced25` | First ten rows. Later edits to the same version corrected claim wording (2026-12-24) and added the bundle check (2026-12-23) |
| 2 | 2026-12-26 | `78fd25bcc48` | Editions, kinds, scope and publisher links per row, with row 10 listed as 10a to 10c by kind of instrument; PROV-N found not to follow the grammar, then corrected with a grammar test; rows 3, 5 and 7 match the claim page again; tests run again |
| 3 | 2026-12-31 | rows not re-run; the pinned commit stays `78fd25bcc48` | A third-party check of the capsule seal envelope, a reproduction outside the repository, the table of negative tests per row (those tests were run on the day), and the AI Act amendment named in row 10b |

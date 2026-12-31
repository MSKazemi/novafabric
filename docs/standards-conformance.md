# Standards and specifications

What NovaFabric implements, how to verify each claim yourself, and — kept deliberately
prominent — **what is not claimed**.

This page exists because "supports EU AI Act" is not a checkable statement. A standards
engineer, an auditor, or a reviewer needs to know *which artefact*, *produced by which
command*, *against which version of which specification*, and *how mature that
implementation is*. Everything below is stated in those terms.

> **The distinction this whole page rests on.** NovaFabric produces **evidence** and
> **conformance receipts**. It does **not** issue verdicts, certificates, or attestations
> of compliance, and no software can. A receipt records that a stated check ran against
> stated inputs and what it observed. Deciding whether that satisfies an obligation is a
> judgement made by a qualified human — an auditor, a notified body, a regulator, a DPO.
>
> The codebase enforces this distinction rather than merely promising it; see
> [Assurance cases §4, "Conformance receipts — never verdicts"](assurance-cases.md).

**Maturity labels** are the project's standard ones and are not rounded up:
**works today** (in `main`, tests pass) · **experimental** (implemented, interface may
change) · **planned** · **future design**. See [Project status](https://github.com/MSKazemi/novafabric/wiki/Project-Status).

---

## 1. Evidence, signing, and provenance formats

These are the load-bearing ones: they define the artefact a third party verifies, and they
are the part of the system that must keep working offline in five years.

| Specification | Version / profile | What NovaFabric does | Verify it yourself | Maturity |
|---|---|---|---|---|
| **in-toto Attestation / DSSE** | DSSE envelope, ECDSA P-256 or Ed25519 | Signs Evidence Bundles, and seals capsules when sealing is configured (opt-in: `novaseal.yaml` + your key), as DSSE envelopes | `nova verify <capsule-dir>` · `nova verify-envelope <file>` | works today (Evidence Bundles); experimental (capsule seals) |
| **RFC 3161** | Time-Stamp Protocol | Adds a trusted timestamp to a seal when a `tsa_url` is configured (opt-in since v0.103.0); CRL caching so verification works air-gapped | `nova verify <capsule-dir>` | experimental (opt-in, part of capsule sealing) |
| **RFC 8785** | JSON Canonicalization Scheme | Canonicalization in two places: the promotion proposal envelope, so `proposal_digest` is reproducible by any JCS implementation, and the payload of an [Acta receipt](acta-receipts.md), whose signature is over the RFC 8785 bytes. Other digests and signatures over JSON do not use JCS; most use sorted-key JSON | inspect `proposal_digest` in the approval written by `nova seal approve` (`nova promote approve` writes none); check a receipt with `verify_receipt` | experimental |
| **JSON Schema** | draft 2020-12 | The packaged schemas in `src/novafabric/schemas/` describe the emitted artefacts; `run-capsule.schema.json` there is the capsule manifest schema in force (the file of the same name in `schemas/` is the v1.0 target, not in force) | `nova validate <run-id>` checks `capsule.yaml`, `env.lock` and `redaction-proof.json`, not every emitted file — or use any 2020-12 validator | works today |
| **Merkle inclusion proofs** | RFC 6962 / 9162 tree hash | NovaSeal Merkle log: RFC 6962 for logs created since ADR-0313 (root v2); legacy v1 roots duplicate the last odd node and verify only with their `tree_size` | `nova merkle-tree <tree.json>` renders the proof tree from a document of leaf hashes | experimental (part of capsule sealing) |
| **SLSA** | provenance for released artefacts | Build provenance and signed release artefacts in the publish pipeline | release attestations on the GitHub release | works today |
| **CycloneDX** | 1.7, AI/ML profile | AI Bill of Materials built from the capsule's evidence files: one `machine-learning-model` component per distinct model in `model-calls.jsonl` with tokens summed per model (no model, only a marked placeholder where model data needs one, when the run made no model call), every tool in `tool-calls.jsonl`, and the datasets the run recorded in `assets.jsonl` and `lineage.jsonl` | `nova export-aibom <capsule-dir>` | experimental |
| **C2PA** | v2.3 content credentials | Provenance manifest for generated media, emitted as **unsigned** JSON (signing deferred) | `nova export-c2pa <capsule-dir>` | experimental |
| **BagIt** | RFC 8493, SHA-256 manifests | Packages every regular file of one capsule as the bag payload, with `manifest-sha256.txt`, `tagmanifest-sha256.txt` and a `verify.sh` script. The bag is not signed: the checksums show that it agrees with its own manifests, not who made it. Refuses a capsule holding a symbolic link (exit 1) or one whose `.seal` fails verification (exit 2); nothing is written | `nova export-examiner bagit <capsule-id> --data-dir <capsule-dir> --output-dir <dir>`, then any BagIt validator | experimental |

**Why this section matters most.** An Evidence Bundle is designed so that stock tools can do part of
the check: `sha256sum` and an ed25519 verifier cover the listed files' digests and the signatures.
The rest (no added files, the manifest fields, the capsule root) needs the bundle's recipe or
`nova verify` ([matrix](standards-evidence-matrix.md#independent-check-of-a-complete-evidence-bundle)). If you can
only check our evidence with our tool, it is not evidence. That constraint is what forced
the choices above toward boring, widely-implemented formats.

## 2. Telemetry and lineage interoperability

NovaFabric records against open conventions rather than a proprietary shape, so capsule
data can leave the system.

| Specification | Version / profile | What NovaFabric does | Verify it yourself | Maturity |
|---|---|---|---|---|
| **OpenTelemetry** | traces; GenAI semantic conventions v1.30.0, experimental upstream and since replaced | Model calls and spans are recorded against the GenAI semconv; `trace.jsonl` is OTel-shaped | inspect `model-calls.jsonl` / `trace.jsonl` in any capsule | works today |
| **OpenLineage** | run events, with the job and datasets inside them | Emits lineage as OpenLineage events for ingestion by Marquez and others | `nova lineage emit-openlineage` | works today |
| **W3C PROV** | PROV-JSON and PROV-N | Exports a run's provenance — the run as a PROV `activity`, each evidence file as an `entity` `wasGeneratedBy` it, plus cross-capsule lineage edges | `nova lineage export-prov` · `--format prov-n` | works today (PROV-JSON); experimental (PROV-N: its `wasGeneratedBy` and `used` lines do not follow the W3C grammar, see the [matrix](standards-evidence-matrix.md#matrix)) |
| **W3C PROV** | PROV-O (RDF) | Maps capsule provenance to PROV-O for the semantic knowledge graph — a *different* surface from `export-prov` above | `nova kg build-provenance --format turtle` with the `novafabric[spkg]` extra | experimental |
| **SHACL** | shape validation | Validates provenance triples on ingest into the knowledge graph | `novafabric[spkg]` extra | experimental |
| **openCypher** | query | Fixed agent → model/tool queries over the embedded KùzuDB (openCypher) store (`nova kg query <agent-id>` — no user-written Cypher); Neo4j-ready Cypher export via `nova lineage export-graph --format cypher` | `nova kg query`, `nova lineage export-graph` | experimental |
| **Model Context Protocol** | MCP tool exchanges | Transparent MCP proxy records tool calls; a conformance suite runs in CI | `nova mcp conformance` · `.github/workflows/mcp-conformance.yml` | experimental |

## 3. Regulatory and management-system frameworks

**Read the caveat before the table.** Everything in this section produces a *document or
receipt derived from captured run facts*. It is an input to a compliance process, never an
output of one. NovaFabric cannot and does not determine whether you comply with any of
these instruments.

The rows are different kinds of document. NovaFabric certifies compliance with none of them:

- **Law and binding rules:** EU AI Act (Regulation (EU) 2024/1689, amended by Regulation (EU)
  2026/1744), GDPR (Regulation (EU) 2016/679), NIS2 (Directive (EU) 2022/2555), HIPAA, ECOA /
  Regulation B, SEC 17a-4, MiFID II (Directive 2014/65/EU) and SEC Rule 613.
- **International standards:** ISO/IEC 42001 and 42005 (paid text; NovaFabric ships none of it).
- **Guidance and policy, not law or standard:** NIST AI RMF 1.0 (voluntary), FDA PCCP guidance,
  SR 26-2 / SR 11-7 (supervisory guidance) and OMB memoranda (instructions to US federal agencies).

| Framework | What NovaFabric produces | Command | Maturity |
|---|---|---|---|
| **EU AI Act** | Annex IV technical-documentation export; risk-tier classification; per-run log records for an authority's request for access to logs (Art. 21(2)); Art. 53 GPAI documentation form; Art. 72 post-market-monitoring report. The per-capsule Art. 12 record-keeping report (one row per Art. 12 paragraph, plus Arts. 13(3)(f), 19(1), 21(2) and 26(6), each `complete` / `partial` / `missing`) is **Python API only**: `novafabric.compliance.export.euaiact_art12.build_art12_report` | `nova export-annex-iv` · `nova classify run` · `nova euaiact export` · `nova export-compliance gpai53` · `nova export-compliance pmm` | experimental |
| **NIST AI RMF 1.0** | Risk report mapped from capsule facts; NIST GenAI profile + CSA agentic overlay over that report (the overlay's subcategory titles are NovaFabric's own descriptions of the evidence checked, not CSA wording) | `nova export-nist-rmf` · `nova export-compliance genai-profile` | experimental |
| **ISO/IEC 42001** | Two different exports. `export-compliance iso42001` maps a control catalog **you supply** (JSON `[{control_id, evidence_kind}]`; no ISO text ships): a control is `evidenced` when its `evidence_kind` is one of the kinds you list with `--evidence` *and* you pass `--capsule`, which binds it to a digest of that capsule. It does not inspect the capsule for that kind. `export-examiner iso42001` packages the capsules created in an audit period with a fixed NovaFabric narrative per clause; every clause it knows is marked `documented` and lists every in-period capsule, so it says nothing about whether a capsule evidences that clause. A period with no capsule is refused and no package is written. The ISO/IEC 42005 impact-assessment skeleton is Python API only (`build_iso42005_impact_assessment`); its six section titles are NovaFabric's own descriptions of what each section holds, not ISO headings | `nova export-compliance iso42001` · `nova export-examiner iso42001` | experimental |
| **GDPR** | Art. 30 Records of Processing; Art. 17 crypto-shredding of PII captured with `nova capture --pii-subject` (ADR-0314; other capsules are not encrypted); DSAR assembly | `nova export-ropa` · `nova pii erase` · `nova dsar assemble` | experimental |
| **FDA PCCP** | Predetermined Change Control Plan document comparing a baseline and a proposed capsule | `nova export-examiner pccp` | experimental |
| **NIS2** | Incident report export | `nova export-nis2` | experimental |
| **HIPAA** | Safe Harbor de-identification proof | `nova export-hipaa-proof` | experimental |
| **OMB M-24-10** (rescinded in April 2025 and replaced by M-25-21) | Risk-tier vocabulary in classification, under the older memorandum's name | `nova classify list-vocabularies` | experimental |
| **SR 26-2 / SR 11-7** | Model-risk evidence file; validation-independence evidence read from the maker-checker record (records independence, never assesses the validation) | `nova export-model-risk` · `nova export-model-independence` | experimental |
| **SEC 17a-4 / MiFID II** | Retention-posture attestation over Evidence Bundles: retention policy, legal hold, WORM lock, per-bundle RFC 3161 timestamp, audit trail (attests posture, never compliance) | `nova export-retention` | experimental |
| **ECOA / Reg B (12 CFR 1002.9)** | Credit-decision specific-reasons evidence pack from a sealed capsule: model call digests, digest-bound inputs, recorded feature-attribution reasons in recorded order (`missing` when no attribution facet — always, today, since `feature_attribution` is not yet a registered run-capsule facet; not a notice, no credit decision, no legal verdict) | `nova export-adverse-action` | experimental |
| **SEC Rule 613 / CAT NMS Plan (event-lifecycle pattern only)** | Firm-owned, lifecycle-ordered agent-event trail from a sealed capsule (origination / decision / authorization / action / disposition, recorded actor identity refs and timestamps; missing required stage → `partial`). Modelled on the CAT event lifecycle — not a CAT submission, not in CAT technical-spec format, never connects to the CAT central repository | `nova export-cat` | experimental |

### Which exporters refuse a broken seal

A capsule whose `.seal` exists but fails verification (edited after sealing, or a damaged or
substituted seal) is treated in one of two ways (works today). A capsule with no `.seal`
still exports, visibly unsigned, unless its seal was
[removed](architecture/sealing-and-verification.md#a-removed-seal) and the NovaSeal log records its
run: that is treated as a failed seal (experimental).

**Refused, with nothing written.** No flag waives it, and `nova verify <capsule>` lists the problem;
the capsule's files stay readable in its directory. A file added after sealing is left out of what
these write, with one exception (works today): `export-system-card` lists the records of a
`scores.jsonl` added after sealing, each marked
[`not_covered`](cli-reference.md#nova-export-system-card-capsule_dir).

- `nova export-evidence` and capsule sets, `export-blob`, `export-rocrate`,
  `export-rocrate-science`, `export-adverse-action`, `export-cat`, `export --html`,
  `lineage export-prov`, `lineage emit-openlineage`, `energy attest`, `eval export-inspect`,
  `session export`, `audit bundle`,
  `evidence bind --key`, `evidence bind-custody`, `evidence completeness --key`,
  `evidence attest-replay`.
- `nova export-c2pa`, `export-system-card`, `export-aibom` and `aibom generate`.
- `nova export-nist-rmf`, `export-compliance genai-profile` and `iso42001`, `export-ropa`,
  `export-examiner bagit`, `export-examiner pccp`,
  `export-examiner iso42001`, and `build_art12_report`.
- Their HTTP routes (409). The library exporters raise `CapsuleSealInvalidError`.

**Written, and marked** — the regulatory reports, because a filing deadline does not wait:
`nova export-annex-iv`, `export-nis2`, `export-hipaa-proof` and `euaiact export`, with their HTTP
routes. They exit 0, print a warning, and carry `seal_status` (`invalid`, `digest_mismatch` or
`not_covered`) and `seal_reason` at the top (of each record for the EU AI Act log). On `invalid`
and `digest_mismatch` nothing read from that capsule is `capsule_verified`: it reads
`unverifiable`. `not_covered` means a file added after sealing was not read, or the seal predates
per-file digests. A file the signed manifest names (a `*_ref`, such as the redaction proof) but
the seal holds no digest for is not `not_covered`: the seal fails, as in `nova verify`.
`--strict` is an option of `export-evidence` and `export-blob` only: it refuses, with exit 1,
a capsule holding any file its seal does not cover.

`nova audit map` and `nova audit coverage` report a `seal_invalid` finding and exit 1. A valid
seal means the bytes it names are unchanged since sealing; it does not identify the signer unless
you pin a CA (`nova verify --ca-bundle`). `nova verify` on an Evidence Bundle does not check the
seal of the capsule copy inside it: unzip the bundle and verify `run-capsule/`.

### Records-retention (WORM) conformance

A separate, installable behavioural test suite that verifies an **object-storage backend**
meets write-once-read-many requirements. It tests the storage, not your compliance.

Eleven cases covering immutability, retention locks, legal holds, lifecycle exemptions,
conditional writes and backend SHA-256 checksum enforcement. Every framework tag runs all
eleven; the tags are **SEC 17a-4**, **MiFID II**, **CFTC 1.31**, **FINRA 4370** and
**FDA 21 CFR Part 11** (`--framework sec-17a-4 | mifid-ii | cftc-1.31 | finra-4370 |
fda-21cfr-11`). A passing report says the storage behaved as the cases expect; it is not a
determination that you meet any of those rules. Backends: S3, MinIO, Ceph RGW
(S3-compatible) and Azure Blob.

```bash
pip install "git+https://github.com/MSKazemi/novafabric#subdirectory=packages/nova_worm_conformance"
nova-worm-test --backend s3 --endpoint https://s3.example.com \
  --bucket my-capsule-store --framework sec-17a-4 --output report.json
```

The package is `nova-worm-conformance`; its console script is `nova-worm-test`. The in-tree
`nova storage validate` is a much narrower pre-flight — it only checks that the bucket's Object
Lock default retention is `COMPLIANCE` (not `GOVERNANCE`, not absent) and does not run the
conformance cases. **Maturity: experimental.**

To attest the retention *posture* of a specific set of Evidence Bundles (not the backend),
`nova export-retention --bundle <zip> --registry <name>` renders the policy window, legal-hold
state, each run's WORM lock, the RFC 3161 timestamp each bundle actually carries, and the
audit-trail entries — each `complete` / `partial` / `missing` with a reason. **Maturity:
experimental.**

## 4. Identity and access (server mode only)

| Specification | What NovaFabric does | Maturity |
|---|---|---|
| **OIDC** | Token verification for the multi-user API | experimental |
| **SAML 2.0** | SSO assertion verification, XML-DSIG with XML-Signature-Wrapping resistance (`novafabric[saml]`) | experimental |
| **SCIM 2.0** | User/group provisioning events | experimental |

None of these are required for local mode, which has no accounts at all.

---

## What is explicitly **not** claimed

Stated plainly, because a standards page that only lists strengths is not useful to anyone
evaluating the project.

1. **No certification, of anything, by anyone.** NovaFabric is not certified, accredited,
   or endorsed under any framework listed here. Nothing on this page has been assessed by a
   notified body, an accredited certification body, or a regulator.

2. **Producing an Annex IV export is not EU AI Act compliance.** The export is a document
   assembled from what a run actually did, on
   [NovaFabric's own checklist of 15 elements](cli-reference.md#the-15-elements-and-the-nine-points-of-annex-iv);
   Annex IV itself has nine points. Whether your system is high-risk, whether the
   documentation is adequate, and whether your obligations are met are determinations for
   qualified people. The same applies to every row in §3.

3. **Conformance receipts are observations, not verdicts.** A receipt says "this check ran,
   against these inputs, and observed this". It does not say "you pass". This is a
   deliberate architectural constraint, not a disclaimer bolted on afterwards.

4. **No byte-exact replay of remote LLM calls.** A byte-exact re-run requires a deterministic
   environment and a per-call seed, which the `exact` check looks for — realistic for a local or on-prem model, not for a
   hosted endpoint that can change under you. The `semantic` check re-executes nothing: it
   scores the text similarity of the recorded responses on a 0.0–1.0 scale. Any claim of "deterministic replay" for
   hosted models should be read carefully, including ours.

5. **Capsule and Evidence Bundle formats are not frozen.** They change until the v1.0
   freeze — additively, with old capsules staying readable, but they move. If you are
   building a long-lived integration against the schema, that is the milestone to watch.

6. **Most of §3 is `experimental`.** Implemented and tested, interface may change. Do not
   build a submission pipeline on an experimental exporter without pinning a version.

7. **Standards coverage is not uniform.** Implementing a *format* (DSSE, CycloneDX) is a
   much stronger claim than mapping to a *framework* (ISO 42001). §1 is where the rigour
   is; §3 is best understood as structured evidence assembly.

---

## For standards bodies and working groups

If you maintain or contribute to any specification above, three things may be useful, and
all three are things we would rather hear about than guess at:

**1. Implementation feedback.** NovaFabric is a real implementation of DSSE + RFC 3161 +
in-toto in an AI-workload context, of the OTel GenAI conventions, and of OpenLineage. Where
a specification was ambiguous, under-specified for AI workloads, or expensive to implement
correctly, that is recorded in the [ADR ledger](decisions.md) — those are exactly the
findings an editor usually has to extract from implementers by hand.

**2. Conformance suites you can run.** `nova-worm-test` (package `nova-worm-conformance`, object-storage WORM) and
`nova mcp conformance` are executable, not prose. If your group wants an independent
implementation to test a draft against, these are available under Apache-2.0.

**3. Corrections.** If any row above misstates your specification — wrong version, wrong
clause, an overstated claim, a profile we do not actually meet — that is a **bug**, and one
we want reported. Open an issue with the `documentation` label, or start a
[Discussion](https://github.com/MSKazemi/novafabric/discussions). A correction from a
specification's own maintainers is the most valuable kind of contribution this page can
receive, and it will be credited in the release notes.

**Contact:** [open a Discussion](https://github.com/MSKazemi/novafabric/discussions) or see
[SUPPORT.md](../SUPPORT.md). For anything security-sensitive use the private reporting path
in [SECURITY.md](../SECURITY.md).

## See also

- [Standards evidence matrix](standards-evidence-matrix.md) — ten claims mapped to code, tests and limits at a pinned commit, including wording that does not match the code
- [Assurance cases](assurance-cases.md) — the receipts-not-verdicts model in detail
- [Concepts](concepts.md) — what a capsule contains and why
- [Benchmarks](benchmarks.md) — measured overhead, every number with its command and hardware
- [Architecture decisions](decisions.md) — the reasoning ledger
- [Trust surfaces](trust-surfaces.md) — what is signed, by whom, and what that proves
- [Human-oversight evidence](human-oversight.md) — EU AI Act Art. 14 and Art. 86 facts as capsule evidence (experimental)
- [Frontier-safety evidence](frontier-safety.md) — runtime events behind frontier-safety framework commitments (experimental)

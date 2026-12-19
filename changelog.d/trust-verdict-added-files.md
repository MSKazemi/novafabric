---
section: Security
---

- **A broken seal now refuses commands that exported over it before** (works today). A
  sealed file edited after sealing, or a damaged seal, refuses, with nothing written and no flag to
  waive it: `export-blob`, `export-rocrate`, `export-rocrate-science`, `export-c2pa`,
  `export-system-card`, `export-adverse-action`, `export-cat`, `export-aibom`, `aibom generate`,
  `export --html`, `lineage export-prov`, `eval export-inspect`, `session export`, `audit bundle`,
  `evidence bind --key`, `evidence bind-custody`, `evidence completeness --key`,
  `dataset provenance-card --from-capsule`, and their HTTP routes (`409`). `nova verify` lists the
  problem and the capsule's files stay readable in its directory. The other exports refused already.
- **No export carries a file added after sealing.** It is left out: an Evidence Bundle lists it
  with its digest in the signed run statement, a blob export names it inside the member the signed
  manifest pins, and `nova verify` prints the list. **Derived files written after sealing are no
  longer exported.** The seal is verified against the `novaseal.yaml` profile `nova verify` loads,
  so a pinned signer CA applies to exports; an absent profile pins nothing.
- The regulatory reports (`export-annex-iv`, `export-nis2`, `export-hipaa-proof`, `euaiact export`
  and their routes) are still written over a broken or edited seal and now say so: `seal_status`
  (`invalid`, `digest_mismatch`, `not_covered`) and `seal_reason`, a warning, and nothing read from
  a broken capsule is `capsule_verified`; the dashboard shows the status beside the result.
  `export-hipaa-proof` and `euaiact export` did not check the seal before. The annex IV JSON Schema
  gains the two optional properties: **copies of the schema taken before this release reject a
  report that carries them.**
- A capsule sealed before per-file digests still exports and is recorded as such. `--strict` on
  `nova export-evidence` and `nova export-blob` refuses any coverage gap, such a seal or a file
  added after sealing: exit 1, the files named, nothing written.
- `nova scan-secrets` scans files added after sealing and reports edited sealed files as tampered;
  `--fail-on` does not exit 0 over a tampered file, an uncovered redaction proof or a seal that
  does not verify, which it now says.
  `nova trust-radar` names uncovered files, never reports `attested` over them and shows no clean
  secret or redaction axis beside them.
- Under a seal made before per-file digests, the NIS2 `actions_taken` row and the EU AI Act
  Art. 12 rows read from event-stream files are `unverifiable`, not `capsule_verified`: that seal
  checks `capsule.yaml` only.
- `nova verify --seal-config` no longer leaves `NOVAFABRIC_SEAL_CONFIG` set in the process.
- A seal refused over a pinned signer CA or TSA anchor now says so (`signer_chain_invalid`,
  `timestamp_untrusted`, `signing_intent_mismatch`) instead of `seal_failed`.
- **Behaviour changes.** A pin in the `novaseal.yaml` profile now applies to exports, as it does to
  `nova verify`:
  - A signer that the profile's `ca_bundle` does not vouch for now refuses export
    (`signer_chain_invalid`): add the issuing CA certificates to that file, or run the export with
    `NOVAFABRIC_SEAL_CONFIG` naming a copy of the profile without `ca_bundle` (and without any
    `crl_` line), which then does not check who signed.
  - A capsule with no timestamp token, under a profile that sets `tsa_ca_certs`, now refuses export
    (`timestamp_untrusted`). No command re-seals a sealed capsule: if it needs no trusted timestamp,
    export with a profile without `tsa_ca_certs`. A new capture with `tsa_url` set and the TSA
    reachable gets a token, but it is a new run.

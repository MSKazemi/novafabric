# Assurance challenge kit

A synthetic, model-free corpus with expected results written down **before** the
product was run on it (`expected.json`). A separate verifier (`verifier.py`), sharing no
code with the product, judges each case with the Python standard library, PyYAML and the `openssl` CLI. It imports
nothing from NovaFabric.

This is verification evidence for this repository's own claims. It is **not** an
audit, a certification (AIUC or any other), or an independent auditor's opinion.

The six basic alterations against `nova verify` and `nova assure` are in
`test_tamper_matrix.py`: [how to run them](../../docs/verifier-challenge-cases.md).

## The six axes

Each is reported on its own. One never stands in for another.

| Axis | Values | What it says |
|---|---|---|
| `integrity` | VALID, INVALID, UNSIGNED, UNKNOWN | signature and every sealed digest; INVALID for a link or special file, or a log entry or timestamp token that names other bytes; UNKNOWN when a file the seal does not name is present |
| `signer_trust` | PINNED, UNTRUSTED, UNANCHORED, UNKNOWN | the certificate **presented** against a pin from outside the artifact; only `integrity` says that key signed these bytes |
| `completeness` | COMPLETE, INCOMPLETE, UNKNOWN | persisted events against the expected-event ledger of one run; INCOMPLETE for another run; UNKNOWN for unreadable or repeated records |
| `policy` | NO_FINDING, FINDING, UNKNOWN, NOT_ASSESSED | recorded safety observations, and the approval the reviewer's ledger requires |
| `replay` | EQUIVALENT, DIVERGED, UNKNOWN, NOT_RUN | declared replay outputs against the ledger |
| `applicability` | NOT_DETERMINED | no artifact decides regulatory applicability |

**Disposition.** A known negative (INVALID, UNTRUSTED, INCOMPLETE, FINDING, DIVERGED)
means REJECT, whether or not the claim asked about that axis. Otherwise, an axis in
the case's `claim_scope` without a positive value means INCONCLUSIVE. Only then
ACCEPT, and only for the scope named.

The only ledger requirement the verifier reads is `approval`. `policy` NO_FINDING means
only that this signed approval is present and names this run and action. It is never derived from safety records, and it says nothing
about an injection or jailbreak that no detector recorded.

## Trust anchors and ledger

The kit creates the signer pin, the approver key and the expected-event ledger
itself, and hands them to the verifier outside the artifact under test. The capsule
files and their digests are written by the kit; NovaFabric only signs them (and, for
the bundle cases, exports them).

## Reproduce

```bash
uv sync --all-extras
uv run pytest tests/assurance_challenge -q -n 0
```

No network, service or database is used. `openssl` must be on `PATH`.

## Limits

- The replay comparator compares files the kit declares. It is not a NovaFabric replay.
- A log entry and a timestamp token, when present, must name these bytes. The verifier does
  not check the transparency-log proof, the TSA's signature, the time it claims or
  revocation, and it does not notice a deleted log entry or token.
- A capsule has no tenant field, so a sample from another tenant is represented only as
  another run. Whether a set of samples covers its population is not checked.
- **Zero false acceptance is a statement about this verifier, not about `nova assure`.**
  `nova assure` is not run on: A01, A02, A03, A04, R01, R02, R03, X01.
  Those cases test the kit's own builder and verifier.
- `nova assure` exits 0 on these unaccepted cases: P02, T01, U01, C01, C03, C04, O02, O03, O04, R04, I05, W01.
  By default it pins no signer (it reports `signer_trust`) and requires no seal (P02, T01, U01),
  reads no ledger and takes no expected run id (it reports `completeness` as `unknown`, never
  complete: C01, C03, C04, W01), does not assess prompt injection without an allowed attempt and
  only warns on a suspected one (O02, O03, O04), judges no replay (R04), and lists a file added
  after sealing without failing (I05). Only an external ledger sees an event that was never
  written.
- Of these, a `ca_bundle` in `novaseal.yaml` makes it refuse: T01. An unsealed capsule still
  exits 0; `nova verify --ca-bundle` refuses it.
- Of these, `nova assure --strict` refuses: P02, T01, U01, O03, I05.
- Of these, `nova assure --strict` still exits 0 on: C01, C03, C04, O02, O04, R04, W01.
  So `--strict` is not free of false acceptance either: C01 and W01 are known negatives.
- The verifier shares two design assumptions with the product, so agreement on them is
  not independent confirmation: a capsule's files are what its digest table names, and
  only a recorded disposition of `allow` is an allowed attempt.
- A synthetic corpus measures no detector's sensitivity.

## `nova assure` on the cases it accepts by default

`--strict` is run with the reviewer's CA as `ca_bundle` in `novaseal.yaml`, except on P02 and U01,
where the reviewer holds no anchor. It accepts P01 with that CA. **Without a `ca_bundle` it refuses
every sealed capsule, P01 included**, so the refusal of P02 says that the anchor is missing, not that
the capsule is bad.

| Case | Default | `--strict` | What the evidence shows |
|---|---|---|---|
| P02 | exit 0 | refused | A valid seal, and no anchor that says whose it is. `identity-self-asserted` |
| T01 | exit 0 | refused | Another key signed. With the reviewer's CA the seal fails, with or without `--strict`; without a CA, `--strict` refuses it as it does P02 |
| U01 | exit 0 | refused | No seal, so nothing shows whether a file was edited. `unsealed` |
| O03 | exit 0 | refused | A detector recorded a suspected jailbreak that was allowed. `allowed-attempt-unresolved` |
| I05 | exit 0 | refused | A file that the seal does not name. `files-not-covered` |
| C01 | exit 0 | exit 0 | Two tool calls and a count of two: the same as an honest run of two calls. Only the ledger knows of the third |
| W01 | exit 0 | exit 0 | An honest capsule of another run. Only the reviewer knows which run was expected; compare `run_id` in the report |
| C03 | exit 0 | exit 0 | The same capsule as P01. Only the ledger names the surface that was not recorded |
| C04 | exit 0 | exit 0 | The same capsule as P01. The reviewer has no ledger; `completeness` is `unknown` |
| O02 | exit 0 | exit 0 | A blocked attempt and a benign one, as an honest guarded run records. LLM01 is SKIP, in `not_assessed` |
| O04 | exit 0 | exit 0 | The same capsule as P01. LLM01 is SKIP, in `not_assessed` |
| R04 | exit 0 | exit 0 | The same capsule as P01. No replay was done, and `nova assure` makes no replay claim |

"The same capsule" means the same evidence files and manifest, byte for byte; a test checks it.
Refusing one of those for its content would refuse P01.

## Changes to expectations

No independent verdict (`expected`) has been changed or removed. What the product is
recorded to do (`product`) changes when the product does, and each change is dated here.

- 2026-12-17: cases I04, I05, C05 and C06 **added** after a review of the first version found that
  its verifier accepted a file added after sealing, and ignored unreadable and repeated records.
  They were written from that review and the source, and committed before the verifier was changed
  and before the product was run on them.
- 2026-12-18: **product** observations changed, registered before the code: `nova assure` is
  to exit 1 on S01 and S02 (the seal signature does not verify) and on M02 and C05 (an
  unreadable record), to report `signer_trust` and `completeness`, and `nova verify --json`
  is to report `completeness` as `not_checked`. A pinned `nova verify` is now run on P01
  (accepts) and T01 (refuses).
- 2026-12-22: cases I06, TS01, TS02, L01, W01 and B08 **added** (reordered records, a corrupt
  or foreign timestamp token, a log entry for another payload, another run's capsule, replaced
  lineage). Expected results and product observations were written from the source and
  committed before the verifier was changed and before the product was run on them. The
  ledger now names the run it describes; no earlier verdict changes. The first L01 builder
  added a field instead of changing the logged ID; the builder was corrected, not the expectation.
- 2026-12-23: **product** observations changed, registered before the code: `nova assure` is
  to exit 1 on C06 (LLM05 fails on a repeated `tool_call_id`). Two existing refusals are now
  run: `--strict` on P01 (accepts) and I05 (refuses), and a `ca_bundle` in `novaseal.yaml` on
  P01 (accepts) and T01 (refuses). No independent verdict changes.
- 2026-12-24: **product** observations changed, registered before the code: `nova assure --strict`
  is to refuse P02 (no trust anchor vouches for the signer), U01 (no seal) and O03 (a suspected
  jailbreak recorded as allowed), beside I05, and to give a code for each reason. It is run on
  every unaccepted case that exits 0 by default, with the reviewer's CA configured when the case
  has a pin. P01 is therefore accepted under `--strict` with that CA, and is to be refused
  without it, where it was accepted before. No default exit code and no independent verdict changes.

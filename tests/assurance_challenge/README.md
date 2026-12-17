# Assurance challenge kit

A synthetic, model-free corpus with expected results written down **before** the
product was run on it (`expected.json`). A separate verifier (`verifier.py`) judges
each case with the Python standard library, PyYAML and the `openssl` CLI. It imports
nothing from NovaFabric.

This is verification evidence for this repository's own claims. It is **not** an
audit, a certification (AIUC or any other), or an independent auditor's opinion.

## The six axes

Each is reported on its own. One never stands in for another.

| Axis | Values | What it says |
|---|---|---|
| `integrity` | VALID, INVALID, UNSIGNED | signature and every sealed digest |
| `signer_trust` | PINNED, UNTRUSTED, UNANCHORED, UNKNOWN | the signer against a pin supplied from outside the artifact |
| `completeness` | COMPLETE, INCOMPLETE, UNKNOWN | persisted events against the expected-event ledger |
| `policy` | NO_FINDING, FINDING, UNKNOWN, NOT_ASSESSED | recorded safety observations and approval binding |
| `replay` | EQUIVALENT, DIVERGED, UNKNOWN, NOT_RUN | declared replay outputs against the ledger |
| `applicability` | NOT_DETERMINED | no artifact decides regulatory applicability |

**Disposition.** A known negative (INVALID, UNTRUSTED, INCOMPLETE, FINDING, DIVERGED)
means REJECT, whether or not the claim asked about that axis. Otherwise, an axis in
the case's `claim_scope` without a positive value means INCONCLUSIVE. Only then
ACCEPT, and only for the scope named.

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
- The verifier does not check the transparency-log proof, RFC 3161 time or revocation.
- `nova assure` checks sealed digests, not signatures. Cases S01 and S02 record that it
  accepts an envelope that `nova verify` rejects. Run `nova verify` for integrity.
- A synthetic corpus measures no detector's sensitivity.

## Changes to expectations

No registered expectation has been changed or removed.

- 2026-12-17: cases I04, I05, C05 and C06 **added** after a review of the first version found that
  its verifier accepted a file added after sealing, and ignored unreadable and repeated records.
  They were written from that review and the source, and committed before the verifier was changed
  and before the product was run on them.

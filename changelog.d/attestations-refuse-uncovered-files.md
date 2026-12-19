---
section: Security
---

- **Signed evidence attestations are no longer issued over files a capsule's seal does not
  cover.** `nova evidence completeness --key`, `bind --key`, `attest-replay` and `bind-custody`
  previously refused at most a broken seal, so their output could speak for files added after
  sealing. Re-check attestations issued for sealed capsules that may have gained files.
  Behaviour changes: these commands now exit 1 and write nothing for a capsule holding a file
  added after sealing or sealed before per-file digests; there is no flag to relax this, and no
  command re-seals a capsule. The exact files anchoring writes (`attestations.jsonl`, the
  checkpoint and the per-stream chains in `.ledger/`) do not cause a refusal, and are never read
  as evidence when added after sealing. `attest-replay` now also refuses a broken seal in every mode (exit 2). Never-sealed
  capsules and the unsigned `completeness` and `bind` reports are unchanged.

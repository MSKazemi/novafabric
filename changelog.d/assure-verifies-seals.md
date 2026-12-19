---
section: Changed
---

- **`nova assure` verifies the seal of a sealed capsule, not only its digests.** A seal that does not
  verify (`integrity: seal_invalid`), or that records no evidence digests at all (`unbound_evidence`;
  before, `no_digests` passed), now exits `1`. Exports still accept a seal made before per-file
  digests. The report adds
  `signer_trust`; no signer is required, so use `nova verify --ca-bundle` to require yours.
- **A `novaseal.yaml` that cannot be used now fails a sealed capsule in `nova assure`.** The report
  says `integrity: unverifiable` and the command exits `1`.
- **`nova assure` exits `1` on visibly incomplete evidence** (`completeness: incomplete`, each gap
  named in `completeness_detail`): an unreadable line in a record file, a capture that stopped part
  way, or fewer distinct `tool_call_id`s than the manifest's `tool_call_count` (check `LLM05` now
  counts a repeated id once). Otherwise `completeness` is `unknown`, never complete.
  `nova verify` now says `Completeness: UNKNOWN` (`--json`: `"completeness": "not_checked"`).
- **`GET /api/assure/{run_id}` returns the same report**, so it now carries `signer_trust`,
  `completeness` and `completeness_detail`, and `overall_status` is `FAIL` in the cases above.
- **`nova export-adverse-action` and `nova export-cat` verify the seal** with the same shared check
  as every other export, against the `novaseal.yaml` profile (a pinned CA applies). A seal that does
  not verify exits `2`. The adverse-action `seal` row is `partial` when the seal does not cover
  every file read.
- **`nova assure --strict` exits `1` when the capsule holds a file its seal does not cover** (added
  after sealing), like `nova verify --strict`. Plain `nova assure` is unchanged for such a file: a
  check that would rest on it is skipped and the exit code stays `0`, and the file is now listed
  (`Not covered by the seal`; `--format json`: `not_covered_by_seal`).

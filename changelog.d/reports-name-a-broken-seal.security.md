---
section: Security
---

- **Reports that do not verify the seal say when it does not verify** (works today). `nova cost estimate`,
  `nova graph agent`, `nova media list`, `nova memory`, `nova lineage import`, `nova pii status`,
  `nova energy report`, `nova kg`, `nova eval offline`, `nova comment list`,
  `nova provenance show` and others read a capsule edited after sealing without a word. They now name the
  finding on stderr; the report and its exit code stay. `nova energy verify` (exit `3`),
  `nova eval contamination-check` (exit `4`) and `nova provenance verify --strict` (exit `1`) no longer pass
  such a capsule. When the check itself cannot run, for example because `novaseal.yaml` has a misspelt key,
  they say that the seal could not be checked and do not blame the capsule; the exit codes are the same. A
  `.seal/manifest.dsse` that cannot be read or is damaged is refused. These commands now read every sealed
  file, which takes longer on a large capsule. See [the reference](docs/cli-reference.md#empty-or-damaged-capsules-works-today).
- **A `.seal/` directory without its signed manifest is said** (works today): readers that fall back to
  `capsule.yaml` log that no seal vouches for it.
- **The run index of `nova query` and the dashboard reads a run again when a file or a dangling link appears at
  `.seal`** (works today). It kept the run's dates from the `capsule.yaml` it had read before.

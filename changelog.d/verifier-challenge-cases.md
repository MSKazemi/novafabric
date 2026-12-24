---
section: Added
---

- **Verifier challenge cases that a third party can run.** Six alterations of a valid capsule and Evidence Bundle, each expected to be refused. Self-run, not an independent audit. They record that `nova verify` and `nova assure` accept a file added to a sealed capsule unless `--strict` is given. See [Verifier challenge cases](docs/verifier-challenge-cases.md). (Works today.)

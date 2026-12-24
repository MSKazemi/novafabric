---
section: Fixed
---

- **Public claims corrected against the code.** Only wording changed; no behaviour did.
  - `nova server start` keeps its data in SQLite and a capsule directory, also with `--backend
    postgres`; some pages suggested that Postgres and row-level security hold it.
  - NovaSeal, `nova api-proxy`, `nova mcp-proxy` and the Docker, Kubernetes and SLURM runners are
    labelled **experimental** on every page. Signed Evidence Bundles **work today**.
  - The README and `llms.txt` say that a capsule stores the full prompts, replies and MCP tool
    content.
  - Custody records are described as modelled on FRE 902(14), not as court-admissible.

---
section: Fixed
---

- **Public claims corrected against the code.** Only wording changed; no behaviour did.
  - `nova server start` keeps its data in SQLite and a capsule directory, also with
    `--backend postgres`. The README, the page for platform teams, the glossary, the FAQ and the
    architecture diagrams said or suggested that Postgres and row-level security hold it.
  - Capsule sealing (NovaSeal), `nova api-proxy`, `nova mcp-proxy` and the Docker, Kubernetes and
    SLURM runners are labelled **experimental** in the README, as they already were in the glossary.
    Signed Evidence Bundles **work today**. The three NovaSeal pages and the standards page now carry
    the same label.
  - The secret scanner has 31 rules; the glossary said 27 and the comparison page 18.
  - The README comparison table says *not verified* where the full comparison does, instead of a dash.
  - The README and `llms.txt` say that a capsule stores the full prompts, replies and MCP tool content.
  - The standards page names the command that writes `proposal_digest`, the capsule schema in force
    and the OpenLineage event type that is emitted.
  - Custody records are described as modelled on FRE 902(14), not as court-admissible.
  - Guard tests now check the rule count, the Postgres wording and the sealing label.

---
section: Fixed
---

- **A dashboard view no longer keeps data after the server refuses to read it again** (experimental). When a reload or
  a further page was answered with HTTP 401 or 403, the Audit tab kept the old entries above an error line, and so
  did Home, Analytics, Reports, the totals above the Runs list, the AI-SBOM coverage, the knowledge graph status and
  topology, the evaluation trends, and a run or comparison read in parts. They now remove what was shown and give the
  server's reason; Audit, Evidence and Runs also drop their count in the sidebar. Any other failure keeps the data
  ([dashboard](docs/dashboard.md)).

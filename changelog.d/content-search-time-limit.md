---
section: Fixed
---
- **A content search on the server now stops after 10 seconds.** `GET /api/runs/search` with
  `scope=content` or `all`, and the console read `search`, end a longer query and answer 504
  instead of holding a server worker for as long as the query takes. No partial result is shown.

---
section: Fixed
---
- **A content search on the server now has 10 seconds in the database.** `GET /api/runs/search`
  with `scope=content` or `all`, and the console read `search`, stop a longer query and answer 504
  instead of holding a server worker for as long as the query takes. No partial result is shown.

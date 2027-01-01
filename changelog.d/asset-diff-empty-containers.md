---
section: Fixed
---
- **Comparing two large asset specs finishes quickly.** With many empty objects or lists in one spec, `nova asset diff` and `GET /api/assets/{name}/diff` could run for minutes, and the dashboard answered nothing else meanwhile.

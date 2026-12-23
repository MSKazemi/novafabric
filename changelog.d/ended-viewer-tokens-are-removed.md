---
section: Fixed
---

- **Issuing a token now removes the issued tokens whose lifetime has ended.** The short-lived token a topology viewer on another origin receives (`POST /api/topology/credential`, experimental) stopped working after 15 minutes, but its record stayed in `tokens.jsonl` for ever: the file grew by one record per mint, and every authenticated request read all of it. Records without an end, revoked tokens still running and unreadable records are left alone. Issuing, revoking and removing now share one lock, so a token issued while another process revokes is not lost. [API reference](docs/api-reference.md).

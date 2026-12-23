---
section: Security
---

- **The MCP evidence server reads an emptied or linked `.seal` as tampered.** A `.seal` that holds no
  signed manifest used to read as merely `sealed: false`; the tools now return `tampered: true`.

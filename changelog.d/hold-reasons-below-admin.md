---
section: Security
---
- `GET /api/holds` cleans what somebody wrote for a credential below `admin`, with the same
  rules as the other record views: a secret that the redaction rules know, an e-mail address or
  an absolute path in a hold reason is no longer shown as stored. The hold reasons inside an
  erasure receipt (`GET /api/compliance/erasure/status`) are cleaned the same way. `admin` gets
  the whole record.

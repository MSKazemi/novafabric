---
section: Changed
---

- **`GET /api/views` cleans the text of a saved view below `admin`.** What looks like a secret, an e-mail address or a
  whole server path in a description, tag, name or query is redacted or shortened, and a view whose filter is changed
  by that is listed without a Runs-view form. The `view_hash` of a view with withheld text reads `[REDACTED]`, there
  and in the console reads `view-list` and `view-show`, so that it cannot confirm a guess. A listing that takes longer
  than 10 seconds to clean is answered 504. Upgrade note: a dashboard that uses a `read` or `operate` token sees the
  cleaned text and cannot apply such a view; the stored files are unchanged, and `admin` and `nova view` show them
  whole. Only known shapes are recognised.

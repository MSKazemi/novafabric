---
section: Security
---

- **Messages no longer show a password that is part of an endpoint URL or a DSN** (works today).
  - `nova server revoke-token` names the server without user info, query or fragment, in errors and in the
    confirmation.
  - `nova storage validate` and `nova export-blob --dest s3://…` leave out the S3 client's own text when the
    endpoint URL holds user info, a query or a fragment. For any other endpoint the text is unchanged.
  - `nova restore` and `nova backup create --profile pg` say that a DSN could not be parsed without quoting it, and
    replace the password in what the database and its client tools report.

---
section: Fixed
---

- **The TypeScript SDK (experimental) matches three more things the server does.** A `{"detail": ...}`
  answer, such as a `422` for `limit` above 500, now puts its reason in the error's `message` and
  `details.detail` instead of only the HTTP status. `getCapsule` types the `findings` list sent with
  `seal_invalid`. `otlpTraceEndpoint({ url, token })` targets a separate `nova serve`, which `nova server`
  does not stand in for, and does not send it the `/v0` token.

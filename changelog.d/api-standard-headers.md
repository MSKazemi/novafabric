---
section: Fixed
---

- **A replay event stream resumes for a standard client** (experimental):
  `GET /v0/replays/{replay_id}/events` honours the `Last-Event-ID` request header, which browsers and
  other event-stream clients send when they reconnect. Before, only the query parameter was read; it
  still works, and wins when both are sent. An id the stream did not send starts it from the first
  event. `/metrics/stream` of `nova serve` no longer breaks on an oversized id.
- **Every 401 of `nova server` names the scheme it wants** (works today): `/v0` and `/scim/v2` send
  `WWW-Authenticate: Bearer ...`, as RFC 9110 requires. The bodies are unchanged, and browsers open no
  sign-in window for this scheme.
- **`api/openapi.yaml` describes `/scim/v2`** (works today): the `application/scim+json` media type,
  the SCIM error body, the resources, the request bodies, `filter`, `startIndex` and `count`, and the
  201 of a created user or group. The TypeScript types follow.
- **Malformed SCIM bodies are answered 400, not 500.** A user sent with a lone surrogate in an email
  was even stored, and every later list of users that reached it failed.

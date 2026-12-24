---
section: Fixed
---

- **The dashboard keeps no data-subject ids in the browser** (experimental): the values suggested by
  the compliance forms (data-subject, incident and deployment ids) were kept in the browser's storage
  without an end. They now stay in the page's memory until a reload or the end of the sign-in, and
  what an earlier version stored is removed when the dashboard starts.
- **Disconnect forgets what was worked on** (experimental): the Home tab's resume list, the evidence
  cart and the last compared pair are removed, and other tabs on the same server go back to the
  connect form. A session that merely ran out leaves them.
- **A client that has a whole replay stops reconnecting** (experimental): resuming
  `GET /v0/replays/{replay_id}/events` of a finished replay after its last numbered event is answered
  204, which ends a standard event-stream client. `GET /v0/replays/{replay_id}` has the final state.
- **One damaged SCIM user no longer breaks the list** (works today): an email that an earlier version
  stored with a character no answer can encode is returned with U+FFFD in its place, and the log names
  the user's id. The stored row is unchanged; provision the user again to correct it.

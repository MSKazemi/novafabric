---
section: Changed
---

- **A mocked server replay runs in the hermetic sandbox, and is refused where no sandbox can start.** Enabling `replays.allow_mocked` no longer runs a capsule's command unisolated: the server uses the sandbox of `nova replay --hermetic`, with the bubblewrap backend only. Off by default; `admin` only, as before.

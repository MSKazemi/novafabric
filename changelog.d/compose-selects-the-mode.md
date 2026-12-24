---
section: Fixed
---

- **`NOVA_MODE`, `NOVA_PORT`, `NOVA_WORKERS` and `NOVA_DB_REVISION` in `deploy/docker/.env` reach the
  container.** The operator guide documented them for the bundled Compose file, which did not pass
  them on. Without them nothing changes. If your `.env` already sets one, it takes effect at the next `make dev-up`.
- **`make dev-up` says ready only when NovaFabric answers.** It looked for the token file, which was
  also there while the container kept failing at start. It waits up to 180 seconds (`WAIT_SECONDS`) and
  prints the token of the mode that runs.
- **The dashboard container names capsules it does not list.** Up to v0.122.0, captures inside the Compose
  container went to `/data/nova/capsules`; the start log now says so when some are there.
- **The `nova serve` start panel no longer says "127.0.0.1 only"** when it listens on another address.

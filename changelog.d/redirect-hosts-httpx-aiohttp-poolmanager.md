---
section: Fixed
---

- **The hosts an `httpx`, `aiohttp` or `urllib3.PoolManager` redirect goes to are listed** (works
  today). With capture on, a redirect these clients followed to another scheme, host or port left
  no network event (`PoolManager`: none for a host outside the URL registry), so the capsule did
  not name that server. Each such hop now adds a network event with its own status and a masked
  URL, as for `requests`, and no extra call record; strict replay refuses an unserved `POST` to it.

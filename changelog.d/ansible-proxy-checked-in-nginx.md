---
section: Fixed
---

- **The Ansible role's TLS proxy no longer logs query strings (experimental).** nginx's default access
  log format wrote the query string and the Referer, where a client may have put a token. The role's
  site now logs the path only. nginx's error log still holds the full request line of a failed request.
  Existing `access.log` files are not changed: check them if clients ever sent `?token=`.
- **An upload just over the server's limit gets the server's error through the Ansible role's proxy.**
  `novafabric_proxy_max_body_size` is now `257m` by default (was `256m`), so the answer is
  `413 payload_too_large` as JSON and not nginx's HTML page.

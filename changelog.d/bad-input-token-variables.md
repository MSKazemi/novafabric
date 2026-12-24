---
section: Fixed
---

- **A token variable that is not UTF-8 is refused by name** (works today). `NOVAFABRIC_SERVE_TOKEN`,
  `NOVAFABRIC_SERVER_TOKEN`, `NOVAFABRIC_SCIM_TOKEN`, `NOVAFABRIC_SELF_TRACE_TOKEN`, `NOVA_ADMIN_TOKEN`,
  `NOVA_COLLECTOR_TOKEN`, and `NOVAFABRIC_API_KEY` and `NOVAFABRIC_TOKEN` in the Python client. A token that is sent
  must also be printable ASCII. The message never shows the value. It used to be a traceback, or a server that started
  with a token no client could send.

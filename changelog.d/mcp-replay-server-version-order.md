---
section: Fixed
---

- Mocked replay no longer reports `faithful` when two MCP servers of one name that report
  different versions are connected to one after the other in another order than at capture, so
  that one server's recorded result is served to the other. Such a replay ends `not_compared`,
  and `--require-faithful` exits 4 (experimental). Servers of one name and one version cannot be
  told apart this way; give them different names.

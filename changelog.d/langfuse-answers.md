---
section: Added
---

- **The Langfuse guide says which versions were tested and what each answer means (experimental).** It
  has a version table with links to Langfuse's own pages, and a table of the answers of Langfuse
  4.104.0 (200, 400, 401, 403, 404, 405, 413, 429, 500 and 503) with the status NovaFabric reports and
  whether it sends again. Offline tests run the exporter against these answers, which are written from
  Langfuse's source, not recorded. The new `answers` check of `integrations/langfuse/live/check.py`
  compares nine of them with a real server; it has not been run against one yet
  ([guide](docs/integrations/langfuse.md#versions)).

---
section: Added
---

- **`nova eval export-inspect` writes `.eval` archives** *(experimental)*. An `--output` name ending
  `.eval` gives an archive that Inspect's reader and log viewer open (checked by hand with 0.3.298); an
  existing file is not replaced. Every export now names what it leaves out or does not know, on stderr
  and in the log's metadata ([details](docs/inspect-eval-logs.md#what-the-export-names-as-missing)).
- **An Inspect export no longer claims what it does not know.** A log with no recorded status said
  `success`, and a JSON export of an imported `.eval` log lost its status, model and task. Aggregates the
  export computes are marked, come after the source's metrics and are not imported back as scores. An
  `.eval` export of a sealed capsule checks the seal before it returns the preserved archive, and returns
  that archive only when no score was added since.

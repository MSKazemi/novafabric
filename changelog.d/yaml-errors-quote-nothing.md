---
section: Fixed
---

- **An error about a YAML file that cannot be read no longer quotes the file.** A damaged
  `capsule.yaml` was quoted in the output of `nova validate`, `nova migrate-format`,
  `nova preservation`, `nova trust-path` and other commands, and the damaged line could hold a key.
  The message still names the kind of error, the line and the column. This applies to every YAML file
  NovaFabric reads, also your own configuration and policy files. The YAML reader's error about bytes
  that are not valid UTF-8 no longer carries the document inside it either.
- **A capsule with an impossible date or number no longer stops a command with a traceback.**
  `nova migrate-format` and `nova trust-path` did so for a value such as `2026-13-45`; they now report
  it like any other damaged manifest.
- **The Langfuse export guide and example sign in with the project id.** They sent it in a header that
  Langfuse 4.104.0 ignores beside a project's key. Langfuse now refuses a key of another project instead of
  accepting the export into it ([guide](docs/integrations/langfuse.md)).

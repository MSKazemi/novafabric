---
section: Added
---

- **Eight more console read operations (experimental, off by default).** With `nova serve --experimental
  --console-read`, the server also answers what `nova annotate queue show`, `nova comment list`,
  `nova eval score list`, `nova experiment list`, `show` and `compare`, and `nova jobs list` and `status`
  print with `--json`, and the Commands tab offers **Run on the server** for them. They change nothing and take
  no path. `nova annotate next` claims an item and has no operation. An experiment comparison reads a run only
  from the server's capsule directory. See `docs/api-reference.md`, "Console read operations".
  Below `admin`, the text in these answers, and in those of `annotate queue list`, `eval score config list`,
  `hitl context verify`, `preservation reseal verify` and `preservation ltv verify`, is cleaned of the secrets,
  e-mail addresses and absolute paths that the rules recognise. A path with a space in it can keep what follows the
  space, and text of any other shape is shown. The `error` of a job is withheld whole.
  A comparison reads the scores of each run once and at most 64 MiB of score logs. It follows a chain of score
  corrections once, whatever the order of the log (also in `nova experiment compare` and the evidence gate). Below
  `admin`, the report of a replay job shows none of the run's text either. A damaged score log is not quoted in the
  server log.

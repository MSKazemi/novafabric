---
section: Fixed
---
- **A linked views directory that came with a project is no longer written to or deleted from.**
  `nova view save`, `nova view rm` and the dashboard refuse when `.novafabric` or
  `.novafabric/views` is a link. If you linked a project's views directory on purpose, name the
  target with `--views-dir` or `NOVAFABRIC_VIEWS_DIR`. A link at `~/.novafabric` still works.

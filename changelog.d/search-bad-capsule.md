---
section: Fixed
---

- **One bad capsule no longer stops `nova search --reindex` or `nova query`.** A lone surrogate in
  a message or a model name is read as U+FFFD. A capsule that cannot be indexed (an unreadable or
  broken `capsule.yaml`, say) is skipped and named, and content search then says its results are
  incomplete. A capsule that claims the `run_id` another capsule holds no longer replaces that
  run's search text. `--reindex` fills the runs index too, so `--since`, `--until` and `--status`
  work on a store that only the CLI wrote. The run list read without an index shows a capsule the
  file system refuses as `unreadable` instead of failing, and a capsule directory whose name is not
  UTF-8 no longer makes `nova query` exit `2`. Capsules removed from the capsule directory leave the
  runs index too. Because `--reindex` now reads every capsule for that index, it is slower than
  before, also on a store that did not change.

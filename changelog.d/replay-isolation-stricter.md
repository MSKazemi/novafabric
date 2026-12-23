---
section: Changed
---

- **Stricter replay isolation: each server replay runs in a new empty directory.** A `mocked` job of `POST /v0/replays` no longer runs in the server's working directory or in the capsule's recorded one, and the directory is removed when the job ends. A command that relies on relative files there no longer finds them.
- **Stricter replay isolation: a recorded working directory is no longer writable by itself.** `nova replay --hermetic` of a capsule that records its working directory now refuses (`check: writable-path`, exit 5) unless it is run from that directory.
- **Stricter replay isolation: a replayed command cannot write the replay result directory.** `nova replay --hermetic` gives the command a temporary directory of its own; the result directory is created after it exits. The report's `hermetic.writable_paths` names it `replay_temp_dir` instead of `replay_result_dir`.
- **Stricter replay isolation: server replays require bubblewrap.** A `mocked` job of `POST /v0/replays` is refused where `bwrap` cannot start; it no longer falls back to Landlock. The published container image does not include `bwrap`.
- **`--hermetic` under Landlock now states that file metadata is not protected.** The report lists `filesystem.metadata` in `hermetic.not_enforced`: permissions, ownership and timestamps can still be changed there.

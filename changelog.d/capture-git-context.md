---
section: Added
---

- **`nova capture` can record the git commit, branch and whether anything is uncommitted
  (experimental, off by default).** Set `NOVAFABRIC_CAPTURE_GIT=on`. The schema had a `git` object that
  said "populated when run inside a git repo", but nothing wrote it, so the git commit of a capsule was
  always `missing` in the comparison with an MLflow run. When a fact is not certain the object is left
  out, and the remote's URL is never recorded. It does not prove which code ran. See the
  [CLI reference](docs/cli-reference.md#recording-the-git-commit-experimental).

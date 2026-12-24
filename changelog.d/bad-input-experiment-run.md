---
section: Fixed
---
- **`nova experiment run` refuses an unusable option before it runs any item** (experimental). An
  `--out` or experiment store that cannot be written, and an empty `--metric`, were found only after
  the whole dataset had run, and the record was lost. They exit 2 at the start, as does an `--out`
  that names the dataset itself. An empty `--runs-dir` or `--experiments-dir` is refused; it meant
  the current directory. A dataset line that is nested too deeply or holds a number with too many
  digits is named by its line instead of a traceback.

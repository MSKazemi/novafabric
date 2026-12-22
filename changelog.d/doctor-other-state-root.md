---
section: Added
---

- **`nova doctor` names seal proposals kept in the other state location.** With `NOVAFABRIC_HOME`
  unset, the seal commands and the server read `$XDG_DATA_HOME/novafabric` (or
  `~/.local/share/novafabric`). A proposal written under `~/.novafabric` before they shared that rule is
  not seen by them. `nova doctor` now lists such capsules by id, with the `mv` command that would move
  one. It only lists them: it reads no proposal, moves no file and creates no directory. Nothing is
  printed when the two locations match or no proposal is found there.

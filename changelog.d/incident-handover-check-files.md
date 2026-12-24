---
section: Added
---

- **`nova verify-envelope --bundle FILE` checks the files that came with an incident handover**
  (experimental). It exits 1 unless they are exactly the ones the signer named, and says which file is
  changed, missing, not named, a symbolic link or unreadable. Without it, the command says that the
  bundle files were not checked. `--format report` prints the handover as plain text: what is stated,
  by whom, what was checked, and what it does not prove.

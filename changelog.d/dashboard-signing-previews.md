---
section: Fixed
---
- **Dashboard: actions that sign now say what they do before they run.** The run evidence export
  names the key the server really uses (`keys/signing_key.pem`), says that it replaces a bundle of
  the same name and that a key created for it stays even if the export is refused, and shows a CLI
  command with the required `--key`. The `nova export-evidence` command builder now requires
  `--output` and `--key`. **Export system card** on the Storage tab asks for confirmation first: it
  signs with `keys/ed25519.pem`, creating it if missing, and the server writes no card file.

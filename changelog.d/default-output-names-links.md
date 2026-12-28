---
section: Fixed
---

- **More commands no longer write through a link at a file name they choose themselves.** A link or
  hard link found there is removed and a new file made, leaving what it pointed to as it was. This
  covers the default file of `nova evidence bind`, `evidence completeness`,
  `evidence attest-replay`, `consent attest`, `incident export`, `promote --slsa-provenance`,
  `audit bundle` and `support-bundle`, and the names made inside a folder you give or beside another
  output: `export-annex-iv`, `dashboard export`, `a2a-card capture --outputs`,
  `export-evidence --dsse`, the replay certificate, registration drafts and the session replay
  result. A path you give is followed as before.
- **A failure while building an audit bundle, a RoPA, a NIST AI RMF report or an Annex IV PDF now
  keeps the earlier file.** The file is opened only for complete output.

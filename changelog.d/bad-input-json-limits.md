---
section: Fixed
---

- **A JSON input past the decoder's limits is one `error:` line, not a traceback (works today).** JSON nested too
  deeply, or holding a number of more than 4,300 digits, crashed 37 commands, for example
  `nova passport verify` and `nova export-foia`. They now print one line and exit 2. The audit log reports such a line
  as invalid and still accepts new entries, and `nova suggest-register` skips it. A damaged keyring key is named by
  path, with what to do, and is never replaced.
  `nova aibom validate` lists a part of the wrong type as a validation error, and `nova kg build --path` refuses a
  folder or a file that is not its graph store; both crashed before.

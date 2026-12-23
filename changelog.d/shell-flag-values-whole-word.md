---
section: Security
---

- **A flag value inside an `sh -c` string is masked as a whole shell word.** A quoted flag or
  `flag=value` string is now recognised, and values with `${VAR:-default}`, command
  substitutions or quoted and escaped parts are masked whole. Only a value made of plain `$VAR`
  or `${VAR}` references is kept, so a recorded `$(cat file)` is now masked too. This is best
  effort and not a shell parser.

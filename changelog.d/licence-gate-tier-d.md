---
section: Security
---
- The dependency licence gate now rejects a release of a dependency that reports a forbidden
  (field-of-use restricted) licence, also when the package has a declaration for an earlier
  licence. Before, the declaration overrode what the installed package said.

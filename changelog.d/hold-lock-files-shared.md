---
section: Fixed
---

- **Legal-hold lock files can be shared, and a lock that cannot be taken says what to change.** A new
  lock file can be read and written by whoever may write its directory, so a restrictive umask no longer makes it
  unopenable for the other users of that directory; files that already exist keep their mode. Where
  only read access to a lock file is possible and the filesystem refuses an exclusive lock on it, as
  Linux NFS does (not tested on an NFS mount), a delete now takes the gate lock shared and still
  keeps hold placement out until it is done. Refusals name the file and the remedy. `nova hold
  create` and `release` print them in place of a traceback, and `POST /api/holds` and the release
  route answer `503`.

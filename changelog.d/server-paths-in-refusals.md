---
section: Fixed
---

- **`nova server` names no server path when it cannot check an offline token.** The answer says so
  in general terms; the path is in the server log only, which names the key file for every such fault,
  also a damaged key or one of the wrong type.
- **`nova serve` refuses a folder where a request names a file to write.** An evidence export to the
  export folder's own name created a file in its place, and later exports failed. The answer is now 400,
  also for a folder above an export folder that does not exist yet.

---
section: Fixed
---

- **The Runs view says what is missing from a run's evidence** (experimental). An open run now says how
  many record lines the server could not read and in which file, and that its seal does not verify;
  before, both were left out, and a run with an unreadable failed call read "No recorded model or tool
  call failed". The Events view says whether the request, response, arguments and result of a call are
  stored, withheld, kept as a digest only, or not recorded, without showing them. A withheld
  duration no longer reads "0 ms", and a withheld status no longer counts as a failure.

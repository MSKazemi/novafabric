---
section: Fixed
---

- **The value printed after a cut-off private key is masked** (rule pack 0.15.9). Where a key had no
  END line, the start of the next line could be read as part of the key, and the value behind it was
  then left as it was. A further line of a key is now read as one only where no value can follow on
  it, or where it starts with 40 base64 characters or more. Capsules written by an earlier release are
  not changed. In replay, a value that such a capsule keeps only as a digest, and that no longer
  matches, is reported as not comparable.

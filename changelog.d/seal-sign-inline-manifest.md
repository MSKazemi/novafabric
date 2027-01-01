---
section: Fixed
---
- **`nova seal sign` takes a long inline JSON manifest on Python 3.12 and 3.13.** It was
  refused with "File name too long". A `--capsule-id` that is a path is now refused before
  anything is signed; before, the bundle could not be stored after the signature was made.

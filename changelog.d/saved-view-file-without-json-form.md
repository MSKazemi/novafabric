---
section: Fixed
---

- **A saved view file with a value that has no JSON form no longer stops the listing.** A view file holding binary
  bytes that are no text, a number too large to print or a lone surrogate made `GET /api/views` or the view listings
  fail; the file is now reported as unreadable and the other views are listed.

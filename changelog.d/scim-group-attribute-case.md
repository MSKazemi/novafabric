---
section: Fixed
---

- **A SCIM group `PUT` with `Members` no longer empties the group.** The server read `members` in
  lower case only, so any other spelling answered 200, removed every member and took the group's
  role from them. The names of a group's attributes are now read in any letter case in `PUT` and
  `POST`, as RFC 7643 says. An attribute given in two spellings is a 400 and changes nothing,
  and so is a body without `members` but with an unknown key that ends in it (`groupMembers`).
  The full name `urn:ietf:params:scim:schemas:core:2.0:Group:members` is read as `members`; attributes
  in an object below that schema name are a 400, misspelt ones too.

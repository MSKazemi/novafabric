---
section: Security
---

- **A SCIM user created with `Active: false` is inactive now.** The server read `active` in lower
  case only, so any other spelling answered 201 and created an active user. The names of a user's
  attributes are now read in any letter case in `POST` and `PATCH`, as RFC 7643 says; `PATCH`
  refused such a spelling with a 400. An attribute given in two spellings is a 400 and changes
  nothing. So is a create without `active` but with an unknown key that ends in it, such as
  `isActive`. The full name `urn:ietf:params:scim:schemas:core:2.0:User:active` is read as `active`;
  attributes in an object below that schema name are a 400, misspelt ones too. To find users that were created active by mistake, compare
  `GET /scim/v2/Users` with your identity provider.

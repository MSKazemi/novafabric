---
section: Fixed
---

- **A SCIM group `PATCH` removes members in the form Entra ID sends.** `remove` with the path
  `members` was refused with a 400, so a person removed from a group in the identity provider kept
  the group's role. It now removes the members in `value`, or all of them without a `value`. A
  `value` of `null` is a 400 and removes nobody, and so is an unknown key without a `value`, such as
  `Value`. `add` now also takes one member as an object. A member entry without a `value` is a 400,
  and so is an `add` without a `value`: `add` answered 200 and added nobody.

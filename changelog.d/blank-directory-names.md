---
section: Fixed
---

- **A blank name is refused for a new SCIM user or group, organization or workspace.** SCIM answers
  400, `/v0/orgs` and `/v0/workspaces` answer 422. A new SCIM `userName` with a space at its start or
  end is a 400 as well, so that it is no second account next to the same name without it. Names
  stored before can still be read, updated and deleted. A request that takes access away still
  does: a create with `active: false` under a refused name stores no user but revokes and blocks
  that name, and a group `PUT` with a blank new name that removes a member is applied and keeps
  the stored name.
- `POST /api/admin/roles` of the dashboard answers 422, not 500, to a subject that cannot be written
  as UTF-8, and a stored name that is not UTF-8 no longer fails the list of roles, organizations,
  workspaces, SCIM users or SCIM groups that it is in: it is shown with escapes.

---
section: Fixed
---

- **Fixed:** a SCIM group `PUT`, `PATCH` or `DELETE` that failed part way no longer leaves
  removed members with the role for good. The roles a change takes away are now revoked before
  the group is saved, so sending the request again finishes the job. A role left behind by an
  earlier failed request is removed by a `PATCH` on any group that removes that member by id
  (`members[value eq "<id>"]`).

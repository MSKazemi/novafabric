---
section: Changed
---

- **A saved view's id is cleaned with its name below `admin`.** The id is made from the name, so where the name is
  cleaned, `GET`/`POST /api/views`, the console reads `view-list` and `view-show` and the `view` of a `trend` show a
  stand-in id, `view-withheld-…`, with `cli_equivalent` and the file path as `[REDACTED]`. A `DELETE` of an unknown id
  no longer names the other ids to such a role, both lists are ordered by the ids they show, `GET /api/views` counts
  view files that cannot be read instead of naming them, and the console offers no command for a stand-in. Upgrade
  note: stored ids and files are unchanged and keep working, in
  requests and in `nova view`. A script with a `read` or `operate` token that takes an id from a listing gets the
  stand-in for such a view; `view-show`, `trend` and `DELETE /api/views/{view_id}` accept it until the server restarts.

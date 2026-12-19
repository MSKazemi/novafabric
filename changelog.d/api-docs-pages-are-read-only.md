---
section: Changed
---

- **The API docs pages are read-only now: there is no "try it".** `/api/docs` (`nova serve`) and
  `/docs` (`nova server`) no longer list the routes or send requests. Each page links to the
  OpenAPI file (`/api/openapi.json` or `/openapi.json`, both still served). Load that file into any
  OpenAPI client to browse or try the routes.

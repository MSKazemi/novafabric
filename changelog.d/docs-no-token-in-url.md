---
section: Fixed
---

- **The deploy skill, the serve request-path page and the dashboard API description no longer teach
  `?token=` links.** The skill told a user to open `/dashboard?token=<token>`, which no longer signs in
  and would put the token in history and logs; it now says to paste the token into the dashboard's
  sign-in field. The request-path page, its diagram and the generated dashboard API description said the
  stream routes still take `?token=`; they take a single-use `?ticket=`, and `?token=` is stripped before routing on
  every route.

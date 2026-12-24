---
section: Fixed
---

- **MetadataStore migration `v002` keeps every run.** It dropped one tenant's run, with exit 0,
  when two tenants had a run with the same id and start time (or both without one), and it
  stopped on any run that started before 2024 or after 2027. Both now stay. Its downgrade stops
  and names a run stored twice instead of dropping one row. Databases already past `v002` are
  not changed, and a run dropped earlier is not brought back. `v004` still keeps only the earliest
  row of a run that one tenant stored under several start times; it now logs how many it drops and
  at most 20 run ids.

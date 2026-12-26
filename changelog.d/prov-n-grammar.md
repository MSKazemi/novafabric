---
section: Fixed
---

- **`nova lineage export-prov --format prov-n` follows the W3C PROV-N grammar.** The output form
  changed: `wasGeneratedBy` and `used` lines now end in the `-` time marker (`used(id; activity, entity, -)`);
  the `prov` prefix, which PROV-N predeclares and forbids declaring, is no longer declared; a name that
  starts with `-` or `.`, or ends with `.`, has that character backslash-escaped; and an activity time
  that is not a valid `xsd:dateTime` (such as month 13) is written as `-`. Update anything that matches
  these lines as text. PROV-JSON is unchanged.

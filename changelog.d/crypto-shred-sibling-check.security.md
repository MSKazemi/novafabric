---
section: Security
---

- **`nova retention apply` checks more before it destroys a subject's key** (experimental). After the
  confirmation prompt it reads the policy, holds, locks and capsules again and destroys only a key that is due in both
  plans: a capsule that arrived, was locked or is no longer due meanwhile keeps the key, and when one is gone or changed
  no key is destroyed in that run. The locks on all of the subject's capsules are checked once more right before the key
  is destroyed, and so is the capsule directory: a capsule of the subject that arrived while the command was running keeps
  the key. A key that was kept once is kept for the whole run. So is the key of a subject that a
  due capsule with a damaged `redaction_manifest.json` names. A closed directory named `lost+found` is passed over only
  when it is the file system's own.
- **`plan` and `apply` say which capsules a crypto-shred does not look at**: those in another store of the same home and
  those deeper than one folder. They share the key, and their encrypted text can no longer be read once it is destroyed.

# Upgrade pre-check golden fixtures

Synthetic capsule directories read by `tests/evidence/test_upgrade_precheck_golden.py` through
`novafabric.evidence.upgrade_precheck.read_upgrade_precheck`. No cluster produced them.

- `valid/`: well-formed records.
- `invalid/`: each has one defect. The reader refuses the whole capsule, or the one claim the
  defect touches, and says why.
- `expected.json`: the exact report for each directory. Change it only with a deliberate change of
  what the reader accepts.

Links, special files and oversized manifests are made by the test, not stored here.

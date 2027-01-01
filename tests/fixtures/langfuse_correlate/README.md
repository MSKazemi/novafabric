# Golden fixture for `correlate_traces`

Made-up capsules and trace readings, and the receipts they give.

| Case | Capsule(s) | State |
|---|---|---|
| Ids derived from the run, one trace id on two servers | `…A1` | `linked` on one, `partial` on the other |
| One trace read in three batches | `…A2` | `linked` |
| Two imported runs of one session, ids the sender chose, one read twice | `…B1`, `…B2` | `linked`, each on its own |
| A trace no capsule claims | none | `orphaned` |
| A run no reading has | `…C1` | `pending` |

A signed capsule that stays unchanged is not here, because it needs a signing key; the test
`test_a_sealed_capsule_is_read_and_left_unchanged` makes one.

`expected.json` was written by the implementation itself. It pins the receipt ids and digests; what
each case should mean is asserted by hand in `tests/interop/test_langfuse_correlate.py`.

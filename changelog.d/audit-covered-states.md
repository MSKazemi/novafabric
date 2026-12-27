---
section: Fixed
---

- **`nova audit` no longer calls a control covered when the records only show that something
  ran.** The numbers change: scores, `covered`/`partial`/`missing` counts, `nova audit map` and
  `coverage` exit codes and `gate_passed` can all differ for the same capsules, so check any
  `--threshold` you use in CI.
  - Controls about accuracy, evaluation or improvement (NIST AI RMF MAP-2.1, MAP-3.1,
    MEASURE-1.1, MEASURE-2.1, MEASURE-2.5 and MANAGE-3.1; EU AI Act `AIA-ART15-ACCURACY`;
    ISO/IEC 42001 `ISO42-9.1-MONITORING-EVAL` and `ISO42-10.1-CONTINUAL-IMPROVEMENT`) are at most
    `partial`, scored at most 50%, unless a capsule holds a score (`scores.jsonl`) or an eval
    result (`eval-results/*.json`) inside the capsule. A score added after sealing goes to the
    score store and is not counted; a correction or withdrawal that is only in the score store is
    not seen either. Failed model calls no longer count for them: a run whose only
    call failed leaves them `missing`.
  - GDPR `GDPR-ART5-DATA-MIN`, `GDPR-ART5-ACCURACY` and `GDPR-ART17-ERASURE` are at most
    `partial`, scored at most 50%: a redaction manifest does not show that the personal data was
    minimised, is accurate or was erased.
  - `nova evidence bind` follows the same rules, so those bindings can be `partial` or
    `unsatisfied` where they were `satisfied`.
  - `POST /api/evidence/{run_id}/bind` answers 413, like the audit report and coverage routes,
    for a record over the server's byte limit.
  - Every audit output now says that `covered` means a supporting record exists, not that the
    obligation is met (`status_meaning` in JSON).
  - A custom profile changes only where it sets the new optional control field `asks_about`
    (`evaluation` or `data_outcome`).

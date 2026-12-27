---
section: Fixed
---

- **`nova export-examiner iso42001` refuses a period with no capsule.** With a wrong `--data-dir`, or
  a period that held nothing, it wrote a package that marked every clause `documented` with no
  evidence, printed success and exited 0. It now exits 1 and writes nothing, as the BagIt and PCCP
  exports do without a capsule; `POST /api/compliance/examiner/iso42001` answers HTTP 422. A script
  that exports a period with no runs now has to handle that exit code. Check packages made earlier:
  `capsule_count: 0` means they hold no evidence.

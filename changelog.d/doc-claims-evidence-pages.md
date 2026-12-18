---
section: Changed
---

- **More precise documentation for evidence you may hand to someone else.** The AIUC-1 crosswalk
  names the evidence category of each ID and states that it does not say a signature is required; its
  source file records, per ID, the gaps and the assumptions about your deployment. The OTLP import
  section of the user guide says which manifest fields were not observed: an imported capsule with
  `status: success` does not show that the run succeeded. The dashboard guide adds what each support
  and health surface reads, and how the Trust Center's four statuses map to other wording.
- **Documentation corrected:** `nova doctor` with no flag runs no check and prints only a hint,
  including no serve-token report.

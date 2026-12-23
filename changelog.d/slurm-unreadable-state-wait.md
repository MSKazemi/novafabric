---
section: Fixed
---

- **A Slurm capture with an unlimited time no longer polls for ever (works today).** With
  `time=unlimited` or `0` there is no deadline, so a job whose state could no longer be read
  was waited for without end and its capsule was never finalised. After 3600 s without a
  readable state the runner now tries to cancel the job and records `timeout` (exit 124) with
  `final_state: UNKNOWN`. This also applies when a deadline is further away than that.

---
section: Changed
---

- **The Airflow operators say which Airflow they support (experimental).** It is Airflow 3.4 (Task SDK
  1.4), stated once in the package. On an older Airflow the operators now refuse to load and name the
  version found; on a newer or unknown one they load and log a warning. The README lists the versions,
  the dependency licences and what the operators can reach
  ([README](integrations/airflow/README.md#supported-versions)).

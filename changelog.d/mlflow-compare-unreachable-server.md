---
section: Fixed
---

- **`nova evidence completeness --coverage --mlflow-uri` ends soon when the MLflow server cannot be reached**
  (experimental). MLflow tries such a connection 8 times, which could take from 4 to 20 minutes. The command now opens
  one connection first, for at most 10 seconds per address or `MLFLOW_HTTP_REQUEST_TIMEOUT`, and reports the run as
  `unreachable` or `timeout`. MLflow's retries for a server that answers are unchanged. A server behind a proxy is
  left to MLflow.

from __future__ import annotations


def validate_run_id(run_id: str) -> bool | None:
    """Whether *run_id* names an MLflow run: always ``None`` (not checked).

    No MLflow lookup is implemented, so the answer is unknown. It used to be
    ``True`` whenever ``MLFLOW_TRACKING_URI`` was set, a claim nothing had
    checked (a verifier never answers ``True`` for what it did not check). The
    ``bool | None`` signature is kept so a real lookup can return ``True`` /
    ``False`` later. The environment is not read.
    """
    return None

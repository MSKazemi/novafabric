from __future__ import annotations

from importlib.metadata import entry_points

from novafabric.evals.adapter import EvalSuiteAdapter
from novafabric.evals.exceptions import EvalSuiteError

_ENTRY_POINT_GROUP = "novafabric.eval_suites"


def load_eval_suite(suite_id: str) -> EvalSuiteAdapter:
    """Discover and return the registered adapter for *suite_id*.

    Searches the ``novafabric.eval_suites`` entry-point group.  Each entry
    point is loaded and instantiated (if it is a class); the first whose
    :meth:`~EvalSuiteAdapter.suite_id` matches ``suite_id`` is returned.

    An entry point that cannot be loaded (an import error in a third-party
    package, a constructor that raises, a ``suite_id()`` that raises) or that
    does not conform to :class:`EvalSuiteAdapter` is skipped, as
    ``nova eval list`` skips it: one broken plugin must not make every other
    suite unusable. If no adapter matches, the error names each skipped entry
    point, since the requested suite may be the broken one.

    Raises
    ------
    EvalSuiteError
        If no loadable, conforming adapter is registered for the given
        ``suite_id``. Never any other exception from a plugin.
    """
    skipped: list[str] = []
    for ep in entry_points(group=_ENTRY_POINT_GROUP):
        try:
            raw = ep.load()
            # Support both class-based and instance-based adapters.
            instance = raw() if callable(raw) else raw
            if not isinstance(instance, EvalSuiteAdapter):
                skipped.append(
                    f"entry point {ep.name!r} loaded object {raw!r} does not "
                    "conform to EvalSuiteAdapter"
                )
                continue
            matches = instance.suite_id() == suite_id
        except Exception as exc:  # noqa: BLE001 - a plugin may raise anything
            skipped.append(
                f"entry point {ep.name!r} could not be loaded: {type(exc).__name__}: {exc}"
            )
            continue
        if matches:
            return instance
    message = f"no eval suite adapter registered for suite_id={suite_id!r}"
    if skipped:
        message += "; skipped: " + "; ".join(skipped)
    raise EvalSuiteError(message)

"""Shared helpers for the OCI-container eval suites (ADR-0308).

NovaFabric publishes no eval images, so a container suite has no usable default:
the operator must name an image they built or host and pin it by digest. This check
runs before Docker is touched so the failure names the exact variables to set,
instead of surfacing as ``invalid OCI digest ''``.

After the run, :func:`parse_container_result` records the digest that was actually
run in the result (the container cannot know its own image digest) and refuses a
result that names another suite.
"""
from __future__ import annotations

from novafabric.evals.exceptions import EvalSuiteError
from novafabric.evals.result import EvalResult
from novafabric.runners._types import ContainerEvalError


def parse_container_result(*, suite_id: str, stdout: bytes, digest: str) -> EvalResult:
    """Parse a container's stdout as an :class:`EvalResult` run from image *digest*.

    ``oci_digest`` names the image that produced the result, so it is the digest
    NovaFabric pinned the run to (Docker refuses an image whose digest differs), not
    whatever the container printed: an image cannot contain its own digest, so a
    container prints ``""`` (which reads as a host-env run) or a stale value. An empty
    value is filled in with *digest*; a different non-empty value is refused, because
    the result would then claim to come from another image.

    ``suite_id`` must equal the adapter's *suite_id*: a result naming another suite
    (a mis-tagged image, or one built for a different benchmark) would be stored and
    compared as that suite's score, so it is refused rather than relabelled.

    Raises:
        EvalSuiteError: stdout is not a valid ``EvalResult``, it names a
            ``suite_id`` other than *suite_id*, or it names an ``oci_digest`` other
            than *digest*.
    """
    try:
        result = EvalResult.model_validate_json(stdout)
    except Exception as exc:
        raise EvalSuiteError(
            f"{suite_id}: failed to parse EvalResult from stdout: {exc}"
        ) from exc
    if result.suite_id != suite_id:
        raise EvalSuiteError(
            f"{suite_id}: the eval container reported suite_id {result.suite_id!r}; "
            f"the result does not come from the {suite_id!r} suite that was run"
        )
    if not result.oci_digest:
        return result.model_copy(update={"oci_digest": digest})
    if result.oci_digest != digest:
        raise EvalSuiteError(
            f"{suite_id}: the eval container reported oci_digest {result.oci_digest!r}, "
            f"but the run was pinned to {digest!r}; the result does not come from the "
            "image it names"
        )
    return result


def require_pinned_image(
    *, suite_id: str, image_var: str, digest_var: str, image: str, digest: str
) -> None:
    """Raise :class:`ContainerEvalError` unless both *image* and *digest* are set.

    Format validation of the digest stays in ``DockerRunner.run_eval_container``.
    """
    missing = [var for var, value in ((image_var, image), (digest_var, digest)) if not value]
    if not missing:
        return
    raise ContainerEvalError(
        f"{suite_id}: {' and '.join(missing)} must be set. NovaFabric publishes no eval "
        f"image, so build or host one and set {image_var} to its reference and "
        f"{digest_var} to its digest (sha256:<64-hex>); see docs/cli-reference.md."
    )

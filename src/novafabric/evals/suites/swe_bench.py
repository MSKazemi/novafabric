"""SWE-bench-verified eval suite adapter (ADR-0033 E-5).

SWE-bench Verified is a curated subset of the SWE-bench software engineering
benchmark where all tasks have been human-verified as solvable.  This adapter
delegates to an OCI-pinned container via
:class:`~novafabric.runners._docker.DockerRunner` and parses the container's
stdout as :class:`~novafabric.evals.result.EvalResult` JSON.
"""
from __future__ import annotations

import os
from pathlib import Path

from novafabric.evals.exceptions import EvalSuiteError
from novafabric.evals.result import EvalResult
from novafabric.evals.suites._container import (
    parse_container_result,
    require_pinned_image,
)
from novafabric.runners._docker import EVAL_CAPSULE_MOUNTPOINT, DockerRunner

_SUITE_ID = "swe-bench-verified-v1"
_SUITE_VERSION = "0.1.0"


class SweBenchAdapter:
    """Adapter for the SWE-bench Verified software engineering benchmark.

    Runs the benchmark inside an OCI-pinned container via
    :class:`~novafabric.runners._docker.DockerRunner`.  The container is
    expected to write an :class:`~novafabric.evals.result.EvalResult`
    JSON object to stdout upon completion.

    No eval image is published (ADR-0308): set ``NOVAFABRIC_SWE_BENCH_OCI_IMAGE`` and
    ``NOVAFABRIC_SWE_BENCH_OCI_DIGEST`` to an image you built or host. ``run()`` raises
    ``ContainerEvalError`` naming the unset variable(s) before Docker is touched.
    """

    def suite_id(self) -> str:
        """Return the stable identifier for this suite."""
        return _SUITE_ID

    def version(self) -> str:
        """Return the semver of this adapter implementation."""
        return _SUITE_VERSION

    def oci_digest(self) -> str:
        """Return the pinned OCI image digest for the SWE-bench eval container.

        Reads ``NOVAFABRIC_SWE_BENCH_OCI_DIGEST`` from the environment.
        Returns ``""`` when unset; ``run()`` then refuses to start (ADR-0308).
        """
        return os.environ.get("NOVAFABRIC_SWE_BENCH_OCI_DIGEST", "")

    def oci_image(self) -> str:
        """Return the OCI image reference for the SWE-bench eval container.

        Reads ``NOVAFABRIC_SWE_BENCH_OCI_IMAGE`` from the environment.
        Returns ``""`` when unset; there is no built-in image (ADR-0308).
        """
        return os.environ.get("NOVAFABRIC_SWE_BENCH_OCI_IMAGE", "")

    def container_argv(self, capsule_mount: str) -> list[str]:
        """Return the argv to execute inside the SWE-bench eval container.

        Parameters
        ----------
        capsule_mount:
            The path inside the container where the capsule is mounted.
        """
        return ["swe-bench-run", "--capsule", capsule_mount]

    def run(self, capsule_path: Path, config: dict[str, str]) -> EvalResult:
        """Execute the SWE-bench Verified suite against *capsule_path*.

        Delegates to :meth:`~novafabric.runners._docker.DockerRunner.run_eval_container`.
        The container's stdout is parsed as :class:`~novafabric.evals.result.EvalResult`
        JSON.

        Parameters
        ----------
        capsule_path:
            Path to the capsule directory on the host.
        config:
            Adapter-specific key=value pairs forwarded as container env vars.

        Raises
        ------
        EvalSuiteError
            If the container exits with a nonzero return code, if the
            stdout cannot be parsed as a valid :class:`EvalResult`, or if it
            names a ``suite_id`` other than this suite's or an ``oci_digest``
            other than the pinned one. An empty
            ``oci_digest`` is filled in with the pinned digest.
        """
        require_pinned_image(
            suite_id=_SUITE_ID,
            image_var="NOVAFABRIC_SWE_BENCH_OCI_IMAGE",
            digest_var="NOVAFABRIC_SWE_BENCH_OCI_DIGEST",
            image=self.oci_image(),
            digest=self.oci_digest(),
        )
        runner = DockerRunner()
        returncode, stdout, stderr = runner.run_eval_container(
            image_ref=self.oci_image(),
            digest=self.oci_digest(),
            capsule_path=capsule_path,
            command=self.container_argv(EVAL_CAPSULE_MOUNTPOINT),
            env=config,
        )
        if returncode != 0:
            stderr_text = stderr.decode(errors="replace").strip()
            raise EvalSuiteError(
                f"{_SUITE_ID}: eval container exited with code {returncode}. "
                f"stderr: {stderr_text}"
            )
        return parse_container_result(
            suite_id=_SUITE_ID, stdout=stdout, digest=self.oci_digest()
        )

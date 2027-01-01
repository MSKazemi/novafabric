"""Kubernetes runner (ADR-0025 Runners.3).

Runs the captured workload as a Kubernetes ``Job``. Uses ``kubectl``
shell-out (not the Python kubernetes client) to keep the runtime
dependency surface minimal — no in-cluster setup required, no extra
deps in pyproject.toml. Capsule artifacts are pulled back to the
local filesystem via ``kubectl cp`` after completion.

Image responsibility (per ADR-0025): the user supplies an image with
NovaFabric installed.

RBAC requirement: the executing principal needs at least
``create``, ``get``, ``watch``, ``delete`` on ``jobs`` and ``pods``
in the target namespace, plus ``get`` on ``pods/log`` and
``pods/exec`` for ``kubectl cp``. No cluster-admin needed.

Anti-patterns explicitly forbidden by this runner (per ADR-0025
§Anti-patterns):
  - No privileged pods (``securityContext.privileged: true``).
  - No host namespaces (``hostNetwork``, ``hostPID``, ``hostIPC``).
  - No ``serviceAccount: cluster-admin`` defaults.
  - No hardcoded image registries.
"""
from __future__ import annotations

import functools
import json
import logging
import shutil
import subprocess
import time
from collections.abc import Callable
from typing import Any

from novafabric._capsule_incomplete import unreadable_record_reason
from novafabric.capture._output_tail import LOOKAHEAD_BYTES, note_stream
from novafabric.runners._env import forwardable_env, scrub_client_output
from novafabric.runners._image import (
    IMAGE_PROVENANCE_KEY,
    image_block,
    parse_kubernetes_image_id,
)
from novafabric.runners._local import OUTPUT_CAP_BYTES, _incomplete
from novafabric.runners._options import coerce_json_object, coerce_str_dict
from novafabric.runners._poll import jittered_sleep
from novafabric.runners._secret_env import SecretKeyRef, parse_secret_env
from novafabric.runners._types import (
    RunnerJobResult,
    RunnerJobSpec,
    attach_interrupted_result,
    interrupted_job_result,
)

_DEFAULT_IN_POD_CAPSULE = "/novafabric/capsule"
#: Why this runner has no wire capture; goes into the capsule (ADR-0272).
_WIRE_CAPTURE_GAP = (
    "the Kubernetes runner does not inject the capture hooks into the pod "
    "(ADR-0272); model_call_count and tool_call_count of 0 do not mean that "
    "no call was made"
)

_log = logging.getLogger(__name__)

#: Waiting reasons that do not clear by themselves: a missing Secret or key
#: (``secret_env``), a ConfigMap, or an unparseable image reference. Held for
#: :data:`_POD_SETUP_GRACE_S` they end the run as a setup failure (owner decision
#: A37), instead of a timeout that names the wrong cause.
_STUCK_WAITING_REASONS = frozenset({"CreateContainerConfigError", "InvalidImageName"})
#: Often transient (a registry blip, a rate limit): never an early exit, only named
#: in the timeout error when one was the last reason seen.
_PULL_WAITING_REASONS = frozenset({"ImagePullBackOff", "ErrImagePull"})
#: How long a stuck reason must hold, without a gap in observation, before the run
#: fails. Measured with the wait loop's own clock (``time.monotonic``).
_POD_SETUP_GRACE_S = 30.0
#: Polls in a row that must say the Job does not exist before the wait ends.
_JOB_GONE_POLLS = 2


class _PodLookupError(Exception):
    """``kubectl get pods`` inside the wait loop did not give a usable answer."""


#: The container of the Job manifest that runs the command. A cluster may add others to
#: the pod (a service mesh, a secrets agent), so it is always asked for by name.
_WORKLOAD = "workload"
# The pod name and, tab-separated, the workload container's resolved image
# (ADR-0307). kubectl's jsonpath prints an empty string for a missing key.
# Statuses are not in manifest order, so the image is picked by name.
_POD_JSONPATH = (
    'jsonpath={.items[0].metadata.name}{"\\t"}'
    '{.items[0].status.containerStatuses[?(@.name=="workload")].imageID}{"\\t"}'
    "{.items[*].metadata.name}"
)
#: How ``kubectl`` answers :data:`_POD_JSONPATH` when the label selects no pod.
_NO_POD_JSONPATH_ERROR = "array index out of bounds"
#: Terminated reasons of a container whose command was never started (the image lacks
#: the program or an interpreter, or it may not be executed).
_NEVER_STARTED_REASONS = frozenset({"StartError", "ContainerCannotRun"})
#: ``security_profile`` values. ``restricted`` asks for what the Pod Security
#: Standards' restricted level and OpenShift's restricted-v2 SCC require.
_SECURITY_PROFILES = frozenset({"restricted"})
#: Every option this runner reads. Another name is refused, not ignored: a
#: misspelt ``security_profile`` would otherwise run the Job unhardened.
_OPTIONS = frozenset({
    "image", "namespace", "service_account", "node_selector", "resources",
    "poll_interval_s", "extra_env", "secret_env", "security_profile",
})


class _NeverStartedError(Exception):
    """The failed pod says its command was never started."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(reason)
        self.reason = reason
        self.message = message


def _masked_excerpt(message: str, scrub: Callable[[bytes], bytes]) -> str:
    """The first 300 characters of a pod's message, masked before it is cut.

    Cutting first would keep the start of a value that crosses the limit.
    """
    return scrub(message.encode(errors="replace")).decode(errors="replace")[:300]


# Accepts the CLI's "k=v,k2=v2" string as well as a real mapping — see
# novafabric.runners._options.
_coerce_str_dict = coerce_str_dict


def _masked_tail(data: bytes | None, scrub: Callable[[bytes], bytes]) -> str:
    """The last 300 characters of ``kubectl``'s error text, masked before it is cut.

    ``kubectl`` may quote the object it read, which holds the ``extra_env`` values;
    cutting first would keep the end of a value that crosses the limit.
    """
    return scrub(data or b"").decode(errors="replace").strip()[-300:]


def _literal(value: str) -> str:
    """*value* as a manifest ``command`` item or env ``value`` that reaches the pod unchanged.

    The kubelet expands ``$(VAR)`` in both and turns ``$$`` into ``$``; doubling
    every ``$`` is its documented escape.
    """
    return value.replace("$", "$$")


def _build_job_manifest(
    *,
    job_name: str,
    namespace: str,
    image: str,
    command: list[str],
    env: dict[str, str],
    in_pod_capsule_dir: str,
    service_account: str | None,
    node_selector: dict[str, str] | None,
    resources: dict[str, Any] | None,
    secret_env: dict[str, SecretKeyRef] | None = None,
    security_profile: str | None = None,
) -> dict[str, Any]:
    """Build a minimal Job manifest. The pod runs the workload, mounts
    an ``emptyDir`` for the capsule (so the in-pod capsule path is
    writable), and exits when the workload exits. ``kubectl cp`` later
    syncs the emptyDir contents back to the local FS."""
    container: dict[str, Any] = {
        "name": _WORKLOAD,
        "image": image,
        "command": [_literal(a) for a in command],
        "env": [{"name": k, "value": _literal(v)} for k, v in env.items()],
        "volumeMounts": [{"name": "capsule", "mountPath": in_pod_capsule_dir}],
        "imagePullPolicy": "IfNotPresent",
        # Anti-pattern enforcement: explicit non-privileged security
        # context (overrideable by the cluster's PSP/PSS but not by us).
        "securityContext": {
            "allowPrivilegeEscalation": False,
            "privileged": False,
            "readOnlyRootFilesystem": False,
            "runAsNonRoot": False,  # image-dependent; left to the user's image
        },
    }
    if resources:
        container["resources"] = resources
    if secret_env:
        # valueFrom.secretKeyRef: the kubelet reads the value at pod start, so it
        # never enters this manifest (ADR-0270 follow-up, experimental).
        container["env"].extend(ref.env_entry(name) for name, ref in secret_env.items())

    pod_spec: dict[str, Any] = {
        "restartPolicy": "Never",
        "containers": [container],
        "volumes": [{"name": "capsule", "emptyDir": {}}],
        # Anti-pattern enforcement: never enable host namespaces.
        "hostNetwork": False,
        "hostPID": False,
        "hostIPC": False,
    }
    if security_profile == "restricted":
        # No runAsUser: the image's user, or the one OpenShift assigns, applies.
        container["securityContext"].update(
            runAsNonRoot=True, capabilities={"drop": ["ALL"]}
        )
        pod_spec["securityContext"] = {
            "runAsNonRoot": True,
            "seccompProfile": {"type": "RuntimeDefault"},
        }
    if service_account:
        pod_spec["serviceAccountName"] = service_account
    else:
        # The namespace's default account was not asked for: the workload gets no token.
        pod_spec["automountServiceAccountToken"] = False
    if node_selector:
        pod_spec["nodeSelector"] = node_selector

    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": job_name, "namespace": namespace},
        "spec": {
            "backoffLimit": 0,  # one shot; no retries (capsule semantics)
            "template": {"spec": pod_spec},
        },
    }


class KubernetesRunner:
    """Run the captured workload as a Kubernetes Job.

    Required ``runner_options``:

    - ``image`` (str) — fully-qualified image reference.
    - ``namespace`` (str) — target namespace; must exist with RBAC for
      jobs/pods/pods-log/pods-exec.

    Optional ``runner_options``:

    - ``service_account`` (str) — pod's serviceAccountName; its token is mounted.
      Without the option the pod runs under the namespace's default account and
      no token is mounted (``automountServiceAccountToken: false``).
    - ``node_selector`` (dict[str, str]) — node selector labels.
    - ``resources`` (dict or a JSON object string) — container resources block,
      e.g. ``{"requests": {"cpu": "1", "memory": "2Gi"},
              "limits": {"cpu": "2", "memory": "4Gi"}}``.
    - ``poll_interval_s`` (float) — Job-status poll interval. Default 2.0.
    - ``extra_env`` (dict[str, str]) — additional env vars to place in the
      pod. The submitting shell's environment is **not** inherited (ADR-0270):
      only ``NOVAFABRIC_*`` and the keys named here are forwarded.

      These land in the Job object as literal ``value:`` entries, readable by
      anyone with ``get job`` in the namespace. Never put a credential here —
      use ``secret_env``, or mount it into the image, so the value never enters
      the manifest.
    - ``secret_env`` (``NAME=SECRET:KEY,...``, a JSON object or a mapping;
      experimental) — variables the kubelet fills from a key of a ``Secret`` in
      the namespace (``valueFrom.secretKeyRef``). The value never enters the Job
      object and the runner never reads the Secret. A malformed item, or a name
      also in ``extra_env``, fails setup before anything is submitted. See
      :mod:`novafabric.runners._secret_env`.
    - ``security_profile`` (``"restricted"``, experimental) — run as non-root
      with every capability dropped and the runtime's default seccomp profile.
      The image must not need root. Unset leaves the manifest as before.

    Any other option name fails setup before anything is submitted.
    """

    name: str = "kubernetes"
    #: Read by the orchestrator, so that every outcome of a run records it.
    wire_capture_gap: str = _WIRE_CAPTURE_GAP
    description: str = (
        "Run the captured workload as a Kubernetes Job. "
        "Requires runner_options['image'] and ['namespace']."
    )

    def __init__(self, *, kubectl_bin: str = "kubectl") -> None:
        self._kubectl = kubectl_bin

    def supports(self) -> tuple[bool, str]:
        if shutil.which(self._kubectl) is None:
            return False, f"`{self._kubectl}` binary not found on PATH"
        # `kubectl version --client` exits 0 if kubectl works, regardless
        # of whether the cluster is reachable. We check cluster reachability
        # separately so the error message is more useful.
        try:
            client = subprocess.run(
                [self._kubectl, "version", "--client", "--output=json"],
                capture_output=True, timeout=5,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            return False, f"could not run `{self._kubectl} version`: {exc}"
        if client.returncode != 0:
            stderr_msg = client.stderr.decode(errors="replace").strip()
            return False, f"`{self._kubectl}` is not usable: {stderr_msg}"

        try:
            cluster = subprocess.run(
                [self._kubectl, "cluster-info"],
                capture_output=True, timeout=5,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            return False, f"could not probe cluster: {exc}"
        if cluster.returncode != 0:
            return False, "kubectl found but cluster not reachable (check kubeconfig)"
        return True, ""

    def _poll_job(
        self, job_name: str, namespace: str, scrub: Callable[[bytes], bytes]
    ) -> dict[str, Any] | str:
        """The Job object from ``kubectl get job -o json``, or why that poll failed."""
        try:
            status = subprocess.run(
                [self._kubectl, "get", "job", job_name, "-n", namespace, "-o", "json"],
                capture_output=True, timeout=10,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            return f"{type(exc).__name__}: {exc}"[:300]
        if status.returncode != 0:
            tail = _masked_tail(status.stderr, scrub)
            return tail or f"kubectl get job exited {status.returncode}"
        try:
            doc = json.loads(status.stdout.decode(errors="replace"))
        except json.JSONDecodeError:
            return "kubectl get job returned non-JSON output"
        if not isinstance(doc, dict):
            return "kubectl get job returned JSON that is not an object"
        return doc

    def _workload_end(self, job_name: str, namespace: str) -> tuple[int, str | None] | None:
        """``(exit code, what killed it)`` of a failed Job's workload container.

        ``None`` when no pod can say (deleted, replaced, lookup failed): the run
        failed, but how the workload ended is not known.

        Raises:
            _NeverStartedError: the container's command was never started.
        """
        try:
            done = subprocess.run(
                [self._kubectl, "get", "pods", "-n", namespace,
                 "-l", f"job-name={job_name}", "-o", "json"],
                capture_output=True, timeout=10,
            )
            for pod in json.loads(done.stdout.decode(errors="replace"))["items"]:
                for container in pod["status"]["containerStatuses"]:
                    if container["name"] != _WORKLOAD:
                        continue
                    end = container["state"]["terminated"]
                    code = end["exitCode"]
                    reason = end.get("reason")
                    if reason in _NEVER_STARTED_REASONS:
                        raise _NeverStartedError(reason, str(end.get("message") or ""))
                    # "ContainerStatusUnknown" carries a made-up 137 from the kubelet.
                    if type(code) is not int or code == 0 or (
                        end.get("reason") == "ContainerStatusUnknown"
                    ):
                        continue
                    if end.get("reason") == "OOMKilled":
                        return code, "OOMKilled"
                    if pod["status"].get("reason") == "Evicted":
                        return code, "Evicted"
                    return code, f"signal {end['signal']}" if end.get("signal") else None
        except _NeverStartedError:
            raise
        except Exception:  # noqa: BLE001 — the exit code must not cost the result
            _log.warning("kubernetes runner: could not read the exit code of job %s", job_name)
        return None

    def _delete_job(
        self, job_name: str, namespace: str, scrub: Callable[[bytes], bytes]
    ) -> dict[str, Any]:
        """``kubectl delete job`` (background propagation removes its pod); the outcome."""
        try:
            done = subprocess.run(
                [self._kubectl, "delete", "job", job_name,
                 "-n", namespace, "--wait=false"],
                capture_output=True, timeout=10,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            return {"cancelled": False, "cancel_error": f"{type(exc).__name__}: {exc}"[:300]}
        if done.returncode != 0:
            tail = _masked_tail(done.stderr, scrub)
            return {"cancelled": False, "cancel_error": tail or f"exit {done.returncode}"}
        return {"cancelled": True}

    def _has_no_pod(self, job_name: str, namespace: str) -> bool:
        """True only when a lookup answered and listed no pod of the Job."""
        try:
            done = subprocess.run(
                [self._kubectl, "get", "pods", "-n", namespace,
                 "-l", f"job-name={job_name}", "-o", "name"],
                capture_output=True, timeout=10,
            )
        except (subprocess.TimeoutExpired, OSError):
            return False  # not known is not "no pod"
        return done.returncode == 0 and not done.stdout.strip()

    def _pod_waiting(
        self, job_name: str, namespace: str, scrub: Callable[[bytes], bytes]
    ) -> tuple[str, str, str] | None:
        """The Job pod's notable waiting ``(reason, message, other)``, or ``None``.

        ``other`` names a container the cluster added beside the workload; it is
        ``""`` for the workload and for an init container, which both keep the
        command from running. These win over an added container; among them a
        stuck reason (:data:`_STUCK_WAITING_REASONS`) wins over a pull reason
        (:data:`_PULL_WAITING_REASONS`). Any other state, or no pod yet, is ``None``.
        Uses the same label selector as the post-loop pod lookup.

        Raises:
            _PodLookupError: kubectl failed, timed out, or did not return a JSON object.
        """
        try:
            done = subprocess.run(
                [self._kubectl, "get", "pods",
                 "-n", namespace,
                 "-l", f"job-name={job_name}",
                 "-o", "json"],
                capture_output=True, timeout=10,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            raise _PodLookupError(f"{type(exc).__name__}: {exc}"[:300]) from None
        if done.returncode != 0:
            tail = _masked_tail(done.stderr, scrub)
            raise _PodLookupError(tail or f"kubectl get pods exited {done.returncode}")
        try:
            doc = json.loads(done.stdout.decode(errors="replace"))
        except json.JSONDecodeError:
            raise _PodLookupError("kubectl get pods returned non-JSON output") from None
        if not isinstance(doc, dict):
            raise _PodLookupError("kubectl get pods returned JSON that is not an object")

        pull: tuple[str, str, str] | None = None
        added: tuple[str, str, str] | None = None
        items = doc.get("items")
        for pod in items if isinstance(items, list) else []:
            status = pod.get("status") if isinstance(pod, dict) else None
            if not isinstance(status, dict):
                continue
            for field in ("initContainerStatuses", "containerStatuses"):
                containers = status.get(field)
                for cs in containers if isinstance(containers, list) else []:
                    state = cs.get("state") if isinstance(cs, dict) else None
                    waiting = state.get("waiting") if isinstance(state, dict) else None
                    if not isinstance(waiting, dict):
                        continue
                    reason = waiting.get("reason")
                    message = waiting.get("message")
                    if reason not in _STUCK_WAITING_REASONS | _PULL_WAITING_REASONS:
                        continue
                    name = cs.get("name")
                    other = str(name) if (
                        field == "containerStatuses" and name not in (None, _WORKLOAD)
                    ) else ""
                    # Whole: the caller masks it before cutting it.
                    found = (str(reason), message if isinstance(message, str) else "", other)
                    if other:
                        added = added or found
                    elif reason in _STUCK_WAITING_REASONS:
                        return found
                    elif pull is None:
                        pull = found
        return pull or added

    def run(self, spec: RunnerJobSpec) -> RunnerJobResult:
        opts = spec.runner_options or {}
        unknown = sorted(str(key) for key in opts if key not in _OPTIONS)
        if unknown:
            return RunnerJobResult(
                exit_code=127, runner_status="failed_setup",
                runner_error=(
                    f"KubernetesRunner does not know runner option(s) {', '.join(unknown)}; "
                    f"the options are {', '.join(sorted(_OPTIONS))}"
                ),
            )
        image = opts.get("image") if isinstance(opts.get("image"), str) else None
        namespace = opts.get("namespace") if isinstance(opts.get("namespace"), str) else None

        if not image:
            return RunnerJobResult(
                exit_code=127, runner_status="failed_setup",
                runner_error=(
                    "KubernetesRunner requires runner_options['image']. "
                    "Pass --runner-option image=<ref>."
                ),
            )
        if not namespace:
            return RunnerJobResult(
                exit_code=127, runner_status="failed_setup",
                runner_error=(
                    "KubernetesRunner requires runner_options['namespace']. "
                    "Pass --runner-option namespace=<ns>."
                ),
            )

        security_profile = opts.get("security_profile")
        if security_profile is not None and security_profile not in list(_SECURITY_PROFILES):
            return RunnerJobResult(
                exit_code=127, runner_status="failed_setup",
                runner_error=(
                    "runner_options['security_profile'] must be 'restricted' or unset"
                ),
            )

        in_pod_capsule = _DEFAULT_IN_POD_CAPSULE
        # Default-deny (ADR-0270). spec.env is the submitting shell's whole
        # environment; a Job object is readable by anyone with `get job` in the
        # namespace and is persisted in etcd, so only NOVAFABRIC_* and the
        # operator's explicit extra_env may cross into it. Defect B2.
        try:
            extra_env = _coerce_str_dict(opts.get("extra_env"), name="extra_env")
            node_selector = (
                _coerce_str_dict(opts.get("node_selector"), name="node_selector") or None
            )
            secret_env = parse_secret_env(
                opts.get("secret_env"), reserved=("NOVAFABRIC_CAPSULE_DIR",)
            )
            resources = coerce_json_object(opts.get("resources"), name="resources")
        except ValueError as exc:
            return RunnerJobResult(
                exit_code=127, runner_status="failed_setup", runner_error=str(exc)
            )
        both = sorted(set(secret_env) & set(extra_env))
        if both:
            return RunnerJobResult(
                exit_code=127, runner_status="failed_setup",
                runner_error=(
                    f"secret_env and extra_env both set {both}; a variable comes "
                    "from a Secret or from a literal value, not both"
                ),
            )
        env = forwardable_env(spec.env, also_allow=extra_env)
        env.update(extra_env)
        env["NOVAFABRIC_CAPSULE_DIR"] = in_pod_capsule
        # A forwarded NOVAFABRIC_* of the same name would sit beside the reference
        # as a literal value: the Secret replaces it, the literal never ships.
        for name in secret_env:
            env.pop(name, None)

        # Job name is derived from run_id (kubernetes name rules: lowercase,
        # alphanumerics + hyphens, max 63 chars).
        job_name = f"nf-{spec.run_id.lower()[:50]}"
        job_identity: dict[str, Any] = {
            "image": image, "namespace": namespace, "job_name": job_name,
            "security_profile": security_profile or "unset",
        }

        service_account = opts.get("service_account")
        if not isinstance(service_account, str):
            service_account = None

        manifest = _build_job_manifest(
            job_name=job_name,
            namespace=namespace,
            image=image,
            command=spec.command,
            env=env,
            in_pod_capsule_dir=in_pod_capsule,
            service_account=service_account,
            node_selector=node_selector,
            resources=resources,
            secret_env=secret_env,
            security_profile=security_profile,
        )

        timeout = spec.timeout_s if spec.timeout_s is not None else 600.0
        poll_interval = opts.get("poll_interval_s", 2.0)
        if not isinstance(poll_interval, (int, float)) or poll_interval <= 0:
            poll_interval = 2.0

        scrub = functools.partial(scrub_client_output, command=spec.command, extra_env=extra_env)

        # 1. Apply the Job manifest via stdin (no temp file, no race).
        try:
            apply = subprocess.run(
                [self._kubectl, "apply", "-f", "-"],
                input=json.dumps(manifest).encode(),
                capture_output=True, timeout=30,
            )
        except subprocess.TimeoutExpired as exc:
            # The API server may have created the Job all the same: not "never
            # started". "NotFound" is not proof either, so only a delete that
            # succeeded counts as cancelled.
            deleted = self._delete_job(job_name, namespace, scrub)
            return RunnerJobResult(
                exit_code=124, runner_status="timeout",
                stderr=scrub(exc.stderr or b""),
                runner_error=f"`kubectl apply` timed out: {exc}; the job may have started" + (
                    "" if deleted["cancelled"] else
                    f"; job {job_name} could not be deleted and may still be running"
                ),
                runner_metadata={
                    **job_identity, **deleted,
                    **_incomplete("stdout", "stderr"),  # no output was read
                },
            )
        except OSError as exc:
            return RunnerJobResult(
                exit_code=127, runner_status="failed_setup",
                runner_error=str(exc),
                runner_metadata=dict(job_identity),
            )
        except (KeyboardInterrupt, SystemExit) as exc:
            # As for a timeout: only a delete that succeeded shows the Job is gone.
            try:
                deleted = self._delete_job(job_name, namespace, scrub)
            except (KeyboardInterrupt, SystemExit):
                raise exc from None
            if deleted["cancelled"]:
                attach_interrupted_result(exc, interrupted_job_result(exc, runner_metadata={
                    **job_identity, **deleted,
                    **_incomplete("stdout", "stderr"),  # no output was read
                }))
            else:
                _log.warning(
                    "interrupted during submit: job %s may still be running (%s); "
                    "the capsule is left unfinalised", job_name, deleted.get("cancel_error"),
                )
            raise

        if apply.returncode != 0:
            return RunnerJobResult(
                exit_code=125, runner_status="failed_setup",
                stdout=scrub(apply.stdout), stderr=scrub(apply.stderr),
                runner_error="kubectl apply failed; see stderr",
                runner_metadata=dict(job_identity),
            )

        # 2. Poll Job status until succeeded/failed or timeout.
        deadline = time.monotonic() + timeout
        pod_name: str | None = None
        succeeded = False
        failed = False
        # Review capture-runners-15: a failed poll (an API-server blip, a throttled
        # kubectl, an expired token) is "status unknown", not the end of the Job —
        # leaving the loop deleted a running Job and reported a timeout.
        poll_errors = 0
        last_poll_error = ""
        job_read = False  # at least one poll answered with the Job
        # "NotFound" is an answer, not a failed poll: the submitted Job was deleted.
        gone_polls = 0
        # A37: the pod's waiting reason, so a container that can never start ends
        # the run as failed_setup instead of a timeout. `stuck_since` is when the
        # current stuck reason was first seen; any other observation, or a failed
        # lookup (state unknown), resets it, so it must hold without a gap.
        last_waiting: tuple[str, str, str] | None = None
        stuck_since: float | None = None
        try:
            while time.monotonic() < deadline:
                doc = self._poll_job(job_name, namespace, scrub)
                if isinstance(doc, str):
                    poll_errors += 1
                    last_poll_error = doc
                    gone_polls = gone_polls + 1 if "(NotFound)" in doc else 0
                    if gone_polls >= _JOB_GONE_POLLS:
                        break
                    jittered_sleep(poll_interval)
                    continue
                gone_polls = 0
                job_read = True
                jstatus = doc.get("status")
                if not isinstance(jstatus, dict):
                    jstatus = {}
                if jstatus.get("succeeded", 0) >= 1:
                    succeeded = True
                    break
                if jstatus.get("failed", 0) >= 1:
                    failed = True
                    break
                try:
                    waiting = self._pod_waiting(job_name, namespace, scrub)
                    if waiting is not None:
                        waiting = (waiting[0], _masked_excerpt(waiting[1], scrub), waiting[2])
                except _PodLookupError as exc:
                    _log.warning(
                        "kubernetes runner: pod lookup for job %s failed, still "
                        "polling the job: %s", job_name, exc,
                    )
                    stuck_since = None
                else:
                    # An added container does not stop the command: no early end for it.
                    if waiting is None or waiting[0] not in _STUCK_WAITING_REASONS or waiting[2]:
                        stuck_since = None
                    elif (
                        stuck_since is None
                        or last_waiting is None
                        or last_waiting[0] != waiting[0]
                    ):
                        stuck_since = time.monotonic()
                    elif time.monotonic() - stuck_since >= _POD_SETUP_GRACE_S:
                        deleted = self._delete_job(job_name, namespace, scrub)
                        return RunnerJobResult(
                            exit_code=127, runner_status="failed_setup",
                            runner_error=(
                                f"the workload container cannot start: {waiting[0]} "
                                f"for at least {_POD_SETUP_GRACE_S:.0f}s"
                                + (f" ({waiting[1]})" if waiting[1] else "")
                            ),
                            runner_metadata={
                                **job_identity, **deleted,
                            },
                        )
                    last_waiting = waiting
                jittered_sleep(poll_interval)
        except (KeyboardInterrupt, SystemExit) as exc:
            # Review capture-runners-03: the Job would otherwise run on. Its pod
            # writes only inside the pod (nothing was copied back), so once the
            # delete is accepted the local capsule can be finalised.
            try:
                deleted = self._delete_job(job_name, namespace, scrub)
            except (KeyboardInterrupt, SystemExit):
                raise exc from None
            if deleted["cancelled"]:
                attach_interrupted_result(exc, interrupted_job_result(exc, runner_metadata={
                    **job_identity, **deleted,
                    "capsule_sync": "failed",  # nothing was copied back
                    **_incomplete("stdout", "stderr"),  # no output was read
                }))
            raise

        # 3. Find the pod (for log retrieval and kubectl cp). The same `get pods`
        # also returns the workload container's status.imageID, the digest the
        # kubelet actually ran (ADR-0307): no extra call, no extra RBAC verb.
        image_resolution: dict[str, Any] = {
            "unresolved_reason": "the workload pod was not found",
        }
        pods_seen = 0
        # Why the lookup itself failed; None when it answered, with or without a pod.
        lookup_error: str | None = None
        try:
            pods = subprocess.run(
                [self._kubectl, "get", "pods",
                 "-n", namespace,
                 "-l", f"job-name={job_name}",
                 "-o", _POD_JSONPATH],
                capture_output=True, timeout=10,
            )
            if pods.returncode == 0 and pods.stdout.strip():
                # errors="replace": a garbled reply must not cost the capsule.
                reply = pods.stdout.decode(errors="replace")
                name, image_id, names = (reply.strip().split("\t") + ["", ""])[:3]
                pod_name = name.strip() or None
                if pod_name:
                    image_resolution = parse_kubernetes_image_id(image_id)
                    pods_seen = len(names.split())
            elif pods.returncode != 0:
                # kubectl names the cause first and then prints debugging text, so
                # search all of it; only what is shown is cut.
                said = (pods.stderr or b"").decode(errors="replace").strip()
                if _NO_POD_JSONPATH_ERROR not in said:
                    lookup_error = (
                        _masked_tail(pods.stderr, scrub)
                        or f"kubectl get pods exit {pods.returncode}"
                    )
        except (subprocess.TimeoutExpired, OSError) as exc:
            lookup_error = f"{type(exc).__name__}: {exc}"[:300]
        no_pod = "the workload pod was not found" if lookup_error is None else (
            f"the workload pod could not be looked up: {lookup_error}"
        )
        if lookup_error is not None:
            image_resolution = {"unresolved_reason": "the pod lookup failed"}

        # 4. Pull stdout/stderr via kubectl logs.
        stdout_bytes = b""
        stderr_bytes = b""
        log_capped = False
        # Why the in-pod capsule was not copied back; None once it was.
        sync_error: str | None = no_pod
        # Why the workload's output was not read; None once it was.
        logs_error: str | None = no_pod
        if pod_name:
            try:
                # The same cap as a local run. More than is kept is asked for, so that a
                # log that was cut shows as one and a key at the cut can be masked: the
                # kubelet stops near the limit, not exactly at it.
                logs = subprocess.run(
                    [self._kubectl, "logs", pod_name, "-n", namespace, "-c", _WORKLOAD,
                     f"--limit-bytes={OUTPUT_CAP_BYTES + LOOKAHEAD_BYTES}"],
                    capture_output=True, timeout=30,
                )
                stdout_bytes = logs.stdout[:OUTPUT_CAP_BYTES]
                log_capped = len(logs.stdout) > OUTPUT_CAP_BYTES
                note_stream(
                    "stdout", stdout_bytes,
                    logs.stdout[OUTPUT_CAP_BYTES:][:LOOKAHEAD_BYTES],
                    capped=log_capped, failed=logs.returncode != 0,
                )
                if log_capped:
                    stdout_bytes += (
                        "\n[novafabric] the pod's log goes on; capture keeps the first "
                        f"{OUTPUT_CAP_BYTES} bytes\n"
                    ).encode()
                if logs.returncode == 0:
                    stderr_bytes, logs_error = logs.stderr, None
                    note_stream("stderr", stderr_bytes)
                else:  # its stderr is kubectl's own error, not the workload's
                    tail = _masked_tail(logs.stderr, scrub)
                    logs_error = tail or f"kubectl logs exit {logs.returncode}"
            except (subprocess.TimeoutExpired, OSError) as exc:
                logs_error = f"{type(exc).__name__}: {exc}"[:300]

            # 5. Sync the in-pod capsule dir back to local FS. `kubectl cp` runs
            # tar inside the container, which kubectl refuses once the pod has
            # completed, so its exit status is what says whether anything came back.
            try:
                copied = subprocess.run(
                    [self._kubectl, "cp",
                     f"{namespace}/{pod_name}:{in_pod_capsule}/.",
                     str(spec.capsule_dir), "-c", _WORKLOAD],
                    capture_output=True, timeout=120,
                )
            except (subprocess.TimeoutExpired, OSError) as exc:
                sync_error = f"{type(exc).__name__}: {exc}"[:300]
            else:
                tail = _masked_tail(copied.stderr, scrub)
                sync_error = (
                    None if copied.returncode == 0
                    else tail or f"kubectl cp exit {copied.returncode}"
                )

        if logs_error:
            stderr_bytes += (
                f"[novafabric] WARNING: the workload's output was not captured: {logs_error}\n"
            ).encode()

        if sync_error:
            if stderr_bytes and not stderr_bytes.endswith(b"\n"):
                stderr_bytes += b"\n"
            stderr_bytes += (
                "[novafabric] WARNING: the in-pod capsule was not copied back: "
                f"{sync_error}\n"
            ).encode()

        if pods_seen > 1:
            stderr_bytes += (
                f"[novafabric] WARNING: the job had {pods_seen} pods; the output and "
                "capsule were read from one of them only\n"
            ).encode()

        # The jsonpath above also fails on a pod with no container status yet, so
        # "no pod" is asked for separately, before the delete removes the pod.
        no_pod_listed = bool(
            job_read and not (succeeded or failed) and gone_polls < _JOB_GONE_POLLS
            and pod_name is None and lookup_error is None
            and self._has_no_pod(job_name, namespace)
        )

        # The Job only says it failed; its pod says how, so ask before deleting it.
        never_started: _NeverStartedError | None = None
        end = None
        if failed:
            try:
                end = self._workload_end(job_name, namespace)
            except _NeverStartedError as exc:
                never_started = exc

        # 6. Best-effort cleanup of the Job (and its Pod).
        deleted = self._delete_job(job_name, namespace, scrub)

        # A copy that reports success can still bring records no reader can use.
        # Looked at after the delete: the pod chose these bytes, and a check that
        # fails on them must leave no Job behind and must not end the capture.
        damage = None
        if not sync_error:
            try:
                damage = unreadable_record_reason(spec.capsule_dir, count_unlooked=False)
            except Exception as exc:  # MemoryError on a line with no end
                damage = (
                    "unreadable_lines: the stream files could not be checked "
                    f"({type(exc).__name__}), so the record of this run is not complete"
                )
        if damage:
            if stderr_bytes and not stderr_bytes.endswith(b"\n"):
                stderr_bytes += b"\n"
            stderr_bytes += (
                "[novafabric] WARNING: the capsule copied back from the pod is damaged: "
                f"{damage}\n"
            ).encode()

        runner_metadata: dict[str, Any] = {
            **job_identity,
            IMAGE_PROVENANCE_KEY: image_block(image, image_resolution),
        }
        if poll_errors:
            runner_metadata["poll_errors"] = poll_errors
            runner_metadata["last_poll_error"] = last_poll_error
        if pod_name:
            runner_metadata["pod_name"] = pod_name
        if logs_error or pods_seen > 1:
            runner_metadata["output_capture"] = "incomplete"  # both streams
        elif log_capped:
            runner_metadata.update(_incomplete("stdout"))
        if pods_seen > 1:
            runner_metadata["pods_seen"] = pods_seen
        if sync_error:
            runner_metadata["capsule_sync"] = "failed"
            runner_metadata["capsule_sync_error"] = sync_error
        elif damage:
            runner_metadata["capsule_sync"] = "damaged"
            runner_metadata["capsule_sync_error"] = damage

        # B3 / ADR-0272 option E, until the loader can actually reach the pod.
        # This runner injects neither `sitecustomize.py` nor `PYTHONPATH`, so the
        # workload runs bare: `model-calls.jsonl` comes back EMPTY no matter what
        # the workload did. Say so. A capsule that silently omits every model
        # call while reporting `success` is worse than one that admits it could
        # not capture -- and the operator can currently only find out by counting
        # lines in a file that looks complete.
        runner_metadata["wire_capture"] = "unavailable"
        runner_metadata["wire_capture_reason"] = _WIRE_CAPTURE_GAP
        stderr_bytes += (
            b"[novafabric] WARNING: wire-level capture did not run. The "
            b"Kubernetes runner does not inject the hook loader into the pod, so "
            b"model-calls.jsonl and tool-calls.jsonl will be empty regardless of "
            b"what the workload did. The container log and the exit code are still "
            b"recorded; env.lock describes the machine that ran nova, not the pod. "
            b"See ADR-0272.\n"
        )

        if gone_polls >= _JOB_GONE_POLLS:
            return RunnerJobResult(
                exit_code=1, runner_status="killed",
                stdout=stdout_bytes, stderr=stderr_bytes,
                runner_error=(
                    f"job {job_name} was deleted before it was seen to finish; "
                    "the workload's exit code is unknown"
                ),
                runner_metadata=runner_metadata,
            )

        if not succeeded and not failed:
            # Here the delete is the cancel: a refused one leaves the Job running.
            runner_metadata.update(deleted)
            # A Job that was never read says nothing about the workload.
            waited = (
                f"workload did not complete within {timeout}s" if job_read else
                f"the job status was never read within {timeout}s, so whether the "
                "workload completed is not known"
            )
            return RunnerJobResult(
                exit_code=124, runner_status="timeout",
                stdout=stdout_bytes, stderr=stderr_bytes,
                runner_error=waited + (
                    f" ({poll_errors} status poll(s) failed; last: {last_poll_error})"
                    if poll_errors else ""
                ) + (
                    "; the job had no pod when the wait ended (admission, quota or "
                    "permissions may have refused it)"
                    if no_pod_listed else ""
                ) + (
                    f"; the pod was last waiting on {last_waiting[0]}"
                    + (f" in container {last_waiting[2]}" if last_waiting[2] else "")
                    + (f" ({last_waiting[1]})" if last_waiting[1] else "")
                    if last_waiting
                    and (last_waiting[0] in _PULL_WAITING_REASONS or last_waiting[2])
                    else ""
                ) + (
                    "" if deleted["cancelled"] else
                    f"; job {job_name} could not be deleted and may still be running"
                ),
                runner_metadata=runner_metadata,
            )

        if never_started is not None:
            detail = _masked_excerpt(never_started.message, scrub)
            return RunnerJobResult(
                exit_code=127, runner_status="failed_setup",
                stdout=stdout_bytes, stderr=stderr_bytes,
                runner_error=(
                    f"the workload was not started: {never_started.reason}"
                    + (f" ({detail})" if detail else "")
                ),
                runner_metadata=runner_metadata,
            )

        exit_code, killed_by = 0, None
        if failed:
            if end is None:
                return RunnerJobResult(
                    exit_code=1, runner_status="unknown",
                    stdout=stdout_bytes, stderr=stderr_bytes,
                    runner_error=(
                        f"job {job_name} failed and no pod says how the workload ended; "
                        "exit code 1 is a placeholder"
                    ),
                    runner_metadata=runner_metadata,
                )
            exit_code, killed_by = end
        return RunnerJobResult(
            exit_code=exit_code, runner_status="killed" if killed_by else "completed",
            runner_error=(
                f"the workload was killed ({killed_by}, exit code {exit_code})"
                if killed_by else None
            ),
            stdout=stdout_bytes, stderr=stderr_bytes,
            runner_metadata=runner_metadata,
        )

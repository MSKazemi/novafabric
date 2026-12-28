"""What the record of a refused dashboard call names, per route.

The handlers of these routes write their own records; ``mutation_audit``'s backstop
uses these for a refusal they leave without one. The names and argument keys are the
handler's own. Each function reads only the request, and names identifiers: never a
token, a key, a certificate or the content of a request.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from novafabric._command_line import Option, gap, nova_command
from novafabric._safe_path import is_safe_path_segment
from novafabric.serve.mutation_audit import Call, Describe, named


def _of_body(call: Call, name: str) -> str | int | float | None:
    """Field *name* of the request body, which is a model or a dict, when it is one value.

    A list or an object is left out: a caller would choose how much the record holds.
    """
    body = call.get("body")
    value = body.get(name) if isinstance(body, dict) else getattr(body, name, None)
    return value if isinstance(value, str | int | float) else None


def _word(value: object, name: str) -> str:
    """*value* as a word of a command line, or the gap ``<name>`` when there is none."""
    return value if isinstance(value, str) and value else gap(name)


def on(command: str, *names: str) -> Describe:
    """Record the path parameters *names*; *command* is a fixed line."""

    def describe(call: Call) -> tuple[dict[str, Any], str]:
        return {n: call[n] for n in names}, command

    return describe


def evaluate(call: Call) -> tuple[dict[str, Any], str]:
    name, version = call["name"], call["version"]
    line = nova_command("nova eval agent", f"{name}@{version}")
    return {"name": name, "version": version}, line


def evaluate_by_id(call: Call) -> tuple[dict[str, Any], str]:
    line = nova_command("nova eval agent", gap("name@version"))
    return {"asset_id": call["asset_id"]}, line


def replay(mode: str, *flags: str) -> Describe:
    line = nova_command("nova replay", gap("capsule_dir"), options=[("--mode", mode), *flags])
    return on(line, "run_id")


def revoke_role(
    call: Call, *, options: Callable[[], Sequence[Option]] = tuple
) -> tuple[dict[str, Any], str]:
    """*options* gives what names the registry, as the handler's own record does."""
    subject, role = call["subject"], call["role"]
    line = nova_command("nova server revoke-role", subject, role, options=options())
    return {"subject": subject, "role": role}, line


def unregister(call: Call) -> tuple[dict[str, Any], str]:
    name, version = call["name"], call["version"]
    line = nova_command("nova unregister", f"{name}@{version}")
    return {"name": name, "version": version}, line


def spec_register(call: Call) -> tuple[dict[str, Any], str]:
    text = _of_body(call, "spec_yaml")
    size = len(text) if isinstance(text, str) else 0
    return {"spec_yaml_len": size}, "nova register <spec.yaml>"


def approve(call: Call) -> tuple[dict[str, Any], str]:
    asset, role = call["asset_id"], _of_body(call, "role")
    actor = _of_body(call, "actor")
    args = {"asset_id": asset, "role": role, "actor": actor}
    approver = _word(actor, "approver")
    return args, nova_command("nova approve", asset, options=[("--approver", approver)])


def promote(call: Call) -> tuple[dict[str, Any], str]:
    to = _of_body(call, "to_status")
    args = {n: call[n] for n in ("name", "version", "asset_id") if n in call}
    target = f"{call['name']}@{call['version']}" if "name" in call else gap("name@version")
    line = nova_command("nova promote direct", target, options=[("--to", _word(to, "status"))])
    return {**args, "to_status": to}, line


def rollback(call: Call) -> tuple[dict[str, Any], str]:
    args = {"name": call["name"], "reason": _of_body(call, "reason")}
    if (version := _of_body(call, "to_version")) is not None:
        args["to_version"] = version
    back = ("--to", version) if isinstance(version, str) else None
    kind = None
    if (asset_type := _of_body(call, "asset_type")) is not None:
        args["asset_type"] = asset_type
        kind = ("--type", asset_type) if isinstance(asset_type, str) else None
    return args, nova_command("nova rollback", call["name"], options=[kind, back])


def score(call: Call) -> tuple[dict[str, Any], str]:
    sent = named(call.get("body"), "name", "evaluator_id")
    return {"run_id": call["run_id"], **sent}, "nova score submit"


def issue_token(call: Call) -> tuple[dict[str, Any], str]:
    return {"label": _of_body(call, "label"), "scope": _of_body(call, "scope")}, ""


def revoke_token(call: Call) -> tuple[dict[str, Any], str]:
    fingerprint = call["fingerprint"]
    known = {"fingerprint": fingerprint} if is_safe_path_segment(fingerprint) else {}
    return known, ""


def assign_role(
    call: Call, *, options: Callable[[], Sequence[Option]] = tuple
) -> tuple[dict[str, Any], str]:
    subject, role = _of_body(call, "subject"), _of_body(call, "role")
    line = nova_command(
        "nova server assign-role",
        _word(subject, "subject"),
        _word(role, "role"),
        options=options(),
    )
    return {"subject": subject, "role": role}, line


def erasure(call: Call) -> tuple[dict[str, Any], str]:
    from novafabric.pii.erasure_audit import subject_audit_ref  # noqa: PLC0415

    subject = _of_body(call, "subject_id")
    # The keyed reference the handler records, never the subject.
    args = {"subject_ref": subject_audit_ref(str(subject))} if str(subject or "").strip() else {}
    return args, "nova pii erase <subject>"


def delete_run(call: Call) -> tuple[dict[str, Any], str]:
    run = call["run_id"]
    line = nova_command(
        "nova capsule delete", run,
        options=[("--registry", "default"), "--force" if call.get("force") else None],
    )
    return {"run_id": run, "force": call.get("force")}, line


def delete_outcome(status: int | None) -> tuple[str, str]:
    """A delete that was refused and one that failed have their own names."""
    if status is not None and status < 500:
        return "capsule_delete_refused", "refused"
    return "capsule_delete_failed", "error"


def seal_bypass(call: Call) -> tuple[dict[str, Any], str]:
    capsule = call["capsule_id"]
    sent = named(call.get("body"), "target_env", "duration_hours")
    hours = sent.get("duration_hours")
    line = nova_command(
        "nova seal bypass", capsule,
        options=[
            ("--duration", f"{hours}h" if isinstance(hours, int) else gap("hours")),
            ("--key", gap("pem")), ("--cert", gap("pem")), ("--reason", gap("reason")),
        ],
    )
    return {"capsule_id": capsule, **sent}, line


def save_view(call: Call) -> tuple[dict[str, Any], str]:
    from novafabric.views import ViewError, slugify_view_name  # noqa: PLC0415

    args: dict[str, Any] = {"overwrite": _of_body(call, "overwrite")}
    if isinstance(name := _of_body(call, "name"), str):
        try:
            args["view_id"] = slugify_view_name(name)
        except ViewError:
            pass  # a name that names no view
    return args, ""


def delete_view(call: Call) -> tuple[dict[str, Any], str]:
    from novafabric.views.model import is_valid_view_id  # noqa: PLC0415

    view = call["view_id"]
    if not is_valid_view_id(view):
        return {}, ""
    return {"view_id": view}, nova_command("nova view rm", view)


def refused_view(status: int, reason: str) -> str:
    """A refused view's text can quote the filter and the name."""
    if status == 409:
        return "a view of this name exists"
    return "no such view" if status == 404 else f"the view was refused (HTTP {status})"

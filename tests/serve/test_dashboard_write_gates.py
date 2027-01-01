"""Every dashboard control that writes is gated on the credential's scope, or listed with a reason.

``GET /api/version`` tells the dashboard which writes this credential does not
hold (``access``). A control that ignores it offers an action the server will
refuse. This guard reads the dashboard source and fails when a component calls a
writing route (POST/PUT/PATCH/DELETE) and none of these holds:

* the route needs only ``read``, so every credential the dashboard connects with has it
  (for ``api.consoleRead``: every route it can reach, see ``CONSOLE_READ``);
* the same file calls ``useActionAvailability`` for exactly that route, and uses the answer;
* ``GATED_BY`` names the file (or the sibling route) whose gate covers the call;
* ``UNGATED`` lists the call with the reason.

It is a source check: it cannot see that a second control in one file leaves out
a gate the first one uses. The behaviour is tested in
``ui/dashboard/tests/unit/role-gates*.test.tsx``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.authz import ROUTE_SCOPES, Scope  # noqa: E402
from novafabric.serve.console_read import OPERATIONS  # noqa: E402
from novafabric.serve.console_upload import UPLOAD_OPERATIONS  # noqa: E402
from novafabric.serve.introspect import route_methods  # noqa: E402

SRC = Path(__file__).resolve().parents[2] / "ui" / "dashboard" / "src"
API = "lib/api.ts"
GATES = "lib/featureGate.ts"

_TABS = "components/dashboard/tabs"
_REGISTRY = f"{_TABS}/registry/useRegistryActions.ts"
_ASSET_LIST = f"{_TABS}/registry/AssetList.tsx"

#: (file, api member) -> (file that holds the gate, the gate's route). For a call made
#: in a hook or form whose button is elsewhere, or two buttons that share one gate.
GATED_BY: dict[tuple[str, str], tuple[str, str]] = {
    (_REGISTRY, "registerAsset"): (f"{_TABS}/RegistryTab.tsx", "POST /api/assets"),
    (_REGISTRY, "evalAsset"): (_ASSET_LIST, "POST /api/assets/{asset_id}/eval"),
    (_REGISTRY, "promoteAsset"): (_ASSET_LIST, "POST /api/assets/{asset_id}/promote"),
    (_REGISTRY, "rollbackAsset"): (_ASSET_LIST, "POST /api/assets/{name}/rollback"),
    (_REGISTRY, "unregisterAsset"): (_ASSET_LIST, "DELETE /api/assets/{name}/{version}"),
    (_REGISTRY, "approveAsset"): (
        f"{_TABS}/registry/ApprovalsDialog.tsx",
        "POST /api/assets/{asset_id}/approve",
    ),
    # Approve and reject sit side by side on each queue item.
    (f"{_TABS}/kg/EntityQueuePanel.tsx", "kgEntityQueueReject"): (
        f"{_TABS}/kg/EntityQueuePanel.tsx",
        "POST /api/kg/entity-queue/{item_id}/approve",
    ),
    # The preview is admin like the export, and only the Export button asks for it.
    ("components/dashboard/EvidenceCartPanel.tsx", "previewEvidenceCart"): (
        "components/dashboard/EvidenceCartPanel.tsx",
        "POST /api/evidence/cart/export",
    ),
    # The form also opens from an alert, where `open_access` of the incident list gates it.
    ("components/dashboard/incidents/IncidentOpenForm.tsx", "incidentOpen"): (
        f"{_TABS}/IncidentsTab.tsx",
        "POST /api/incidents",
    ),
}

_RUN_EXPLORER = "run explorer: the buttons hold the gates (runs/actionMeta.ts), not this file"
_ADMIN_TAB = "Admin tab: its own first read needs admin, so no other credential sees the control"

#: (file, api member) -> why this write has no scope gate. Keep it short.
UNGATED: dict[tuple[str, str], str] = {
    **{
        (f"{_TABS}/RunsTab.tsx", name): _RUN_EXPLORER
        for name in (
            "exportEvidence",
            "forensicReplay",
            "dryRunReplay",
            "semanticReplay",
            "exactReplay",
            "redact",
            "deleteRun",
        )
    },
    (f"{_TABS}/runs/RunsSavedViewsBar.tsx", "saveView"): _RUN_EXPLORER,
    (f"{_TABS}/runs/RunsSavedViewsBar.tsx", "deleteView"): _RUN_EXPLORER,
    (f"{_TABS}/admin/TokensPanel.tsx", "issueToken"): _ADMIN_TAB,
    (f"{_TABS}/admin/TokensPanel.tsx", "revokeToken"): _ADMIN_TAB,
    (f"{_TABS}/admin/RoleManagementPanel.tsx", "assignRole"): _ADMIN_TAB,
    (f"{_TABS}/admin/RoleManagementPanel.tsx", "revokeRole"): _ADMIN_TAB,
    (f"{_TABS}/admin/DatabaseOpsPanel.tsx", "capsuleMigrate"): _ADMIN_TAB,
    (f"{_TABS}/admin/IngestCapsulePanel.tsx", "ingestCapsule"): _ADMIN_TAB,
    ("components/dashboard/TopologyLauncher.tsx", "mintTopologyCredential"): (
        "no control of its own: asked for when a viewer on another origin reports ready"
    ),
}

#: Files that send a writing request without lib/api.ts, and why that is fine.
RAW_WRITES: dict[str, str] = {
    "lib/browserSession.ts": "sign-in and sign-out (/api/session is public)",
    "components/dashboard/compliance/exportApi.ts": (
        "POST /api/compliance/export/{kind} needs only read"
    ),
}

#: The one call whose route is chosen when it runs. The server has no route with a
#: parameter for it: each read operation is a route of its own, the scope checked is that
#: route's, and a path without one is denied. So the call needs no gate only while every
#: route it can reach needs ``read``, or is listed here.
CONSOLE_READ = "/api/console/read/{}"
_CONSOLE_READS = CONSOLE_READ.removesuffix("{}")

#: Read operations that need more than ``read``: path -> (scope, why the call has no gate).
CONSOLE_READ_ABOVE_READ: dict[str, tuple[Scope, str]] = {
    f"{_CONSOLE_READS}pii-status": (
        Scope.admin,
        "tells about people; Run shows the server's refusal in words to other credentials",
    ),
    f"{_CONSOLE_READS}kg-audit": (
        Scope.audit,
        "the graph's audit report; Run shows the server's refusal in words to other credentials",
    ),
}

_READ_METHODS = {"GET", "HEAD", "OPTIONS"}
_METHOD = re.compile(r"\bmethod\s*:\s*(?:(['\"`])(\w+)\1|(\S+))")
_RAW_WRITE = re.compile(r"\bmethod\s*:\s*['\"`](?:POST|PUT|PATCH|DELETE)\b", re.I)
_FUNCTION = re.compile(r"^(export )?(?:async )?function (\w+)", re.M)
_MEMBER = re.compile(r"^  (\w+)\s*[:(]", re.M)
_TOP_LEVEL = re.compile(r"^\S", re.M)
_ALIAS = re.compile(r"\}\s*=\s*api\b(?!\.)|=\s*api\s*;|\bapi\s*\[|\(\s*api\s*[,)]")


@dataclass(frozen=True)
class Write:
    name: str
    #: How a component refers to it: ``api.name`` or an exported function.
    member: bool
    verb: str
    path: str


@lru_cache(maxsize=None)  # each test checks the same few hundred files
def _code(text: str) -> str:
    """*text* without comments (``://`` inside a string is not one)."""
    return re.sub(r"(?<![:'\"`])//[^\n]*", "", re.sub(r"/\*.*?\*/", "", text, flags=re.S))


def _template(raw: str) -> str:
    return re.sub(r"\$?\{[^}]*\}", "{}", raw).split("?")[0]


def _first_path(text: str) -> str | None:
    m = re.search(r"/api/(?:\$\{[^}]*\}|[^'\"`\s$])*", text)
    return _template(m.group(0)) if m else None


def _verbs(body: str) -> list[tuple[int, str]]:
    """Each ``method:`` in *body* that does not only read; ``?`` when it is computed."""
    found = [(m.end(), (m.group(2) or "?").upper()) for m in _METHOD.finditer(body)]
    return [(at, verb) for at, verb in found if verb not in _READ_METHODS]


def api_writes(api_ts: str) -> list[Write]:
    """Every writing request ``lib/api.ts`` offers, by the name a component calls."""
    text = _code(api_ts)
    functions: dict[str, tuple[bool, str]] = {}
    for m in _FUNCTION.finditer(text):
        end = text.find("\n}", m.start())
        functions[m.group(2)] = (bool(m.group(1)), text[m.start() : end])

    # A private function that writes is a helper; so is one that calls a helper.
    helpers: dict[str, tuple[str, str | None]] = {}

    def requests(body: str) -> list[tuple[str, str]]:
        found = [(verb, _first_path(body) or "?") for _, verb in _verbs(body)]
        for name, (verb, base) in helpers.items():
            for call in re.finditer(rf"\b{name}\b(?=\s*[<(])", body):
                rest = body[call.end() :]
                if base is None:
                    found.append((verb, _first_path(rest) or "?"))
                else:  # the helper holds the path; the first argument fills it
                    arg = re.search(r"\(\s*'([^']*)'", rest)
                    found.append((verb, base.replace("{}", arg.group(1), 1) if arg else "?"))
        return found

    growing = True
    while growing:
        growing = False
        for name, (exported, body) in functions.items():
            if exported or name in helpers:
                continue
            inner = body.split("\n", 1)[-1]
            made = requests(inner)
            if made:
                base = re.search(r"/api/\S*", inner) if _verbs(inner) else None
                helpers[name] = (made[0][0], _first_path(base.group(0)) if base else None)
                growing = True

    writes = [
        Write(name, False, verb, path)
        for name, (exported, body) in functions.items()
        if exported
        for verb, path in requests(body)
    ]
    start = text.index("export const api = {")
    after = _TOP_LEVEL.search(text, text.index("\n", start) + 1)
    members = text[start : after.start() if after else len(text)]
    heads = list(_MEMBER.finditer(members))
    for i, head in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(members)
        writes += [
            Write(head.group(1), True, verb, path)
            for verb, path in requests(members[head.start() : end])
        ]
    return writes


def gate_routes(gates_ts: str) -> dict[str, str]:
    """``FEATURE_CAPABILITY`` key -> the route it names."""
    text = _code(gates_ts)
    routes: dict[str, str] = {}
    for m in re.finditer(r"\broute: '([^']+)'", text):
        keys = re.findall(r"^  (\w+): \{", text[: m.start()], re.M)
        routes[keys[-1]] = m.group(1)
    return routes


def _is_gated(source: str, route: str, routes: dict[str, str]) -> bool:
    for key in (k for k, r in routes.items() if r == route):
        for m in re.finditer(
            rf"const (\w+) = useActionAvailability\(\s*FEATURE_CAPABILITY\.{key}\b", source
        ):
            if re.search(rf"\b{m.group(1)}\.(?:enabled|status)\b", source):
                return True
    return False


def _console_read_routes() -> dict[tuple[str, str], Scope]:
    return {
        (method, path): scope
        for (method, path), scope in ROUTE_SCOPES.items()
        if path.startswith(_CONSOLE_READS)
    }


def problems(
    sources: dict[str, str],
    *,
    gated_by: dict[tuple[str, str], tuple[str, str]],
    ungated: dict[tuple[str, str], str],
    raw_writes: dict[str, str],
) -> list[str]:
    scopes = {
        (method, _template(path)): (f"{method} {path}", scope)
        for (method, path), scope in ROUTE_SCOPES.items()
    }
    routes = gate_routes(sources[GATES])
    code = {name: _code(text) for name, text in sources.items() if name != API}
    out: list[str] = []
    used: set[tuple[str, str]] = set()

    for write in api_writes(sources[API]):
        if write.path == CONSOLE_READ:
            behind = {
                path: scope
                for (method, path), scope in _console_read_routes().items()
                if method == write.verb
            }
            if behind:
                out += [
                    f"{write.name}: reaches {write.verb} {path}, which needs {scope.value}"
                    for path, scope in behind.items()
                    if scope is not Scope.read
                    and CONSOLE_READ_ABOVE_READ.get(path, (None, ""))[0] is not scope
                ]
                continue
        known = scopes.get((write.verb, write.path))
        if known is None:
            out.append(f"{write.name}: {write.verb} {write.path} is not in ROUTE_SCOPES")
            continue
        route, scope = known
        if scope in (Scope.read, Scope.public):
            continue
        call = rf"\bapi\s*\??\.\s*{write.name}\b" if write.member else rf"\b{write.name}\b"
        for name, source in code.items():
            if write.name not in source or not re.search(call, source):
                continue
            if _is_gated(source, route, routes):
                continue
            site = (name, write.name)
            if site in ungated:
                used.add(site)
                continue
            if site in gated_by:
                used.add(site)
                holder, gate = gated_by[site]
                method, _, path = gate.partition(" ")
                same_scope = ROUTE_SCOPES.get((method, path)) is scope
                if same_scope and _is_gated(code.get(holder, ""), gate, routes):
                    continue
                out.append(f"{name}: {write.name} ({route}) names a gate that is not in {holder}")
                continue
            out.append(
                f"{name}: {write.name} sends {route} (needs {scope.value}) without a gate. "
                "Give it a FEATURE_CAPABILITY entry with that `route`, disable the control with "
                "useActionAvailability and show ActionGateNote."
            )

    for name, source in code.items():
        if _ALIAS.search(source):
            out.append(f"{name}: call `api.<name>` directly, so this check can see the call")
        if _RAW_WRITE.search(source) and name not in raw_writes:
            out.append(f"{name}: sends a write without lib/api.ts")
    out += [f"stale entry: {site}" for site in (set(gated_by) | set(ungated)) - used]
    out += [
        f"stale entry: {name}" for name in raw_writes if not _RAW_WRITE.search(code.get(name, ""))
    ]
    return sorted(out)


def _sources() -> dict[str, str]:
    return {
        str(p.relative_to(SRC)): p.read_text(encoding="utf-8")
        for pattern in ("*.ts", "*.tsx")
        for p in SRC.rglob(pattern)
    }


def _check(sources: dict[str, str]) -> list[str]:
    return problems(sources, gated_by=GATED_BY, ungated=UNGATED, raw_writes=RAW_WRITES)


def test_every_write_is_gated_or_listed_with_a_reason() -> None:
    assert _check(_sources()) == []


def test_the_reader_finds_the_writes() -> None:
    # Each shape lib/api.ts uses: a plain post, a delete, a wrapped post, a path
    # held by the helper, an exported function.
    found = {(w.name, w.verb, w.path) for w in api_writes(_sources()[API])}
    assert {
        ("applyDashboardDocument", "POST", "/api/dashboards/apply"),
        ("deleteRun", "DELETE", "/api/runs/{}"),
        ("exactReplay", "POST", "/api/runs/{}/replay/exact"),
        ("exportEvidenceCart", "POST", "/api/evidence/cart/export"),
        ("mintTopologyCredential", "POST", "/api/topology/credential"),
    } <= found
    # No request helper call is left out of the list.
    text = _code(_sources()[API])
    calls = re.findall(r"^  .*\b(?:postJson|postCart|postReplay|deleteRequest)\s*[<(]", text, re.M)
    assert len(found) >= len(calls) - 1  # postReplay itself calls postJson


# --- The guard fails for what it is there to catch -------------------------------

NEW_PANEL = "components/dashboard/tabs/NewPanel.tsx"


def _with_member(sources: dict[str, str], member: str) -> dict[str, str]:
    head = "export const api = {\n"
    assert sources[API].count(head) == 1
    return {**sources, API: sources[API].replace(head, head + member)}


def _only_new(sources: dict[str, str]) -> list[str]:
    return [p for p in _check(sources) if "newWrite" in p or p.startswith(NEW_PANEL)]


@pytest.mark.parametrize(
    "member",
    [
        "  newWrite: () => postJson<unknown>('/api/kg/init', {}),\n",
        "  newWrite: () =>\n    deleteRequest<unknown>(`/api/runs/${encodeURIComponent('x')}`),\n",
        "  newWrite: (body: unknown) => fetch('/api/kg/init', { method: 'POST' }),\n",
    ],
)
def test_a_new_ungated_write_fails(member: str) -> None:
    sources = _with_member(_sources(), member)
    sources[NEW_PANEL] = "<button onClick={() => api.newWrite()} />"
    (problem,) = _only_new(sources)
    assert problem.startswith(NEW_PANEL)
    assert "without a gate" in problem


def test_the_console_read_call_reaches_the_read_operations_and_nothing_else(
    tmp_path: Path,
) -> None:
    # That an operation changes nothing is not visible from its scope: it is tested for
    # each one in test_console_read.py, which fails for an operation it does not name, and
    # for the upload checks in test_console_upload.py.
    every = (*OPERATIONS.values(), *UPLOAD_OPERATIONS.values())
    operations = {("POST", op.path): op.scope for op in every}
    above = {("POST", path): scope for path, (scope, _) in CONSOLE_READ_ABOVE_READ.items()}
    assert operations == {**dict.fromkeys(operations, Scope.read), **above}
    assert _console_read_routes() == operations
    app = create_app(token="t" * 32, capsule_dir=tmp_path, console_read_enabled=True)
    mounted = {
        (method, path)
        for path, method in route_methods(app)
        if path.startswith(_CONSOLE_READS)
    }
    assert mounted == set(operations)
    # One segment only, so the call cannot name a route elsewhere.
    assert "`/api/console/read/${encodeURIComponent(slug)}`" in _sources()[API]


@pytest.mark.parametrize("scope", [s for s in Scope if s is not Scope.read])
def test_a_console_route_that_needs_more_than_read_fails(
    monkeypatch: pytest.MonkeyPatch, scope: Scope
) -> None:
    monkeypatch.setitem(ROUTE_SCOPES, ("POST", f"{_CONSOLE_READS}label-set"), scope)

    assert _check(_sources()) == [
        f"consoleRead: reaches POST {_CONSOLE_READS}label-set, which needs {scope.value}"
    ]


def test_another_method_on_the_console_read_path_is_not_covered() -> None:
    sources = _with_member(
        _sources(), "  newWrite: () => deleteRequest(`/api/console/read/${x}`),\n"
    )
    (problem,) = _only_new(sources)
    assert problem == f"newWrite: DELETE {CONSOLE_READ} is not in ROUTE_SCOPES"


def test_a_new_put_helper_is_seen() -> None:
    sources = _with_member(_sources(), "  newWrite: () => putJson('/api/kg/init', {}),\n")
    sources[API] += (
        "\nasync function putJson(path: string) {\n  fetch(path, { method: 'PUT' });\n}\n"
    )
    (problem,) = _only_new(sources)
    assert problem == "newWrite: PUT /api/kg/init is not in ROUTE_SCOPES"


def test_a_gate_counts_only_when_it_is_for_the_route_and_used() -> None:
    sources = _with_member(_sources(), "  newWrite: () => postJson('/api/kg/init', {}),\n")
    call = "<button disabled={!gate.enabled} onClick={api.newWrite} />"

    def panel(key: str, rest: str) -> list[str]:
        gate = f"const gate = useActionAvailability(FEATURE_CAPABILITY.{key});\n"
        return _only_new({**sources, NEW_PANEL: gate + rest})

    assert panel("kgInit", call) == []
    assert len(panel("kgIngest", call)) == 1  # another route's gate
    assert len(panel("kgInit", "<button onClick={api.newWrite} />")) == 1  # read, never used


def test_removing_a_gate_fails() -> None:
    sources = _sources()
    for name in (f"{_TABS}/StorageTab.tsx", _ASSET_LIST, "components/dashboard/EvidenceCartPanel.tsx"):
        broken = {**sources, name: sources[name].replace("useActionAvailability(", "ignored(")}
        assert _check(broken), name


@pytest.mark.parametrize(
    "source",
    [
        "fetch('/api/kg/init', { method: 'POST' })",
        "const { kgInit } = api;",
        "const client = api;",
        "api['kgInit']()",
    ],
)
def test_a_write_the_reader_could_not_follow_fails(source: str) -> None:
    assert len(_only_new({**_sources(), NEW_PANEL: source})) == 1


def test_an_entry_nothing_needs_any_more_fails() -> None:
    extra = {**UNGATED, ("gone.tsx", "gone"): "left over"}
    found = problems(_sources(), gated_by=GATED_BY, ungated=extra, raw_writes=RAW_WRITES)
    assert found == ["stale entry: ('gone.tsx', 'gone')"]


def test_every_listed_call_has_a_reason() -> None:
    above = (why for _, why in CONSOLE_READ_ABOVE_READ.values())
    assert all(reason.strip() for reason in (*UNGATED.values(), *RAW_WRITES.values(), *above))

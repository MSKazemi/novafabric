"""Single-file offline HTML renderer for a ``CapsuleView`` (ADR-0140 P2).

Emits exactly **one** self-contained ``.html`` file satisfying the normative
contract of ``the private design/spec/capsule-viewer-v0.md`` Part 2:

- zero external requests — no CDN, fonts, images, scripts, ``fetch``/sockets;
- all CSS inline in ``<style>``; no JavaScript at all (no-JS static tables);
- the ``CapsuleView`` JSON embedded inline in
  ``<script type="application/json" id="capsule-view-data">`` for View-Source
  inspection;
- renders fully from ``file://`` with no server and no build toolchain.

The page is a human-readable *view*, not a cryptographic verifier (D4/D6):
it states plainly that real verification is ``nova verify`` / the signed
Evidence Bundle. Uses Jinja2 (existing Tier-A runtime dependency; ADR-0024).
"""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Collection
from pathlib import Path
from typing import Any

from jinja2 import Environment
from markupsafe import Markup

from novafabric._safe_path import atomic_write_bytes, publish_bytes
from novafabric.compliance.export._seal_guard import sealed_export
from novafabric.eval.scores import ScoreSource, imported_human_note
from novafabric.viewer.view import build_capsule_view

_TEMPLATE = """\
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ page_title }}</title>
<style>
:root { color-scheme: light dark; }
body { font-family: system-ui, sans-serif; margin: 2rem auto; max-width: 60rem;
       padding: 0 1rem; line-height: 1.5; }
h1 { font-size: 1.4rem; border-bottom: 2px solid currentColor; padding-bottom: .4rem; }
h2 { font-size: 1.1rem; margin-top: 2rem; }
table { border-collapse: collapse; width: 100%; font-size: .9rem; }
th, td { border: 1px solid rgba(128,128,128,.5); padding: .35rem .6rem; text-align: left; }
th { background: rgba(128,128,128,.15); }
code { font-family: ui-monospace, monospace; font-size: .85em; }
.none { opacity: .65; font-style: italic; }
.notice { border: 1px solid rgba(128,128,128,.5); background: rgba(128,128,128,.1);
          padding: .6rem .8rem; margin: 1rem 0; font-size: .9rem; }
footer { margin-top: 2.5rem; font-size: .8rem; opacity: .75; }
</style>
</head>
<body>
<h1>{{ page_title }}</h1>
<p class="notice">{{ view.notes }} This page is a human-readable summary rendered
offline from the capsule; it is <strong>not</strong> a cryptographic verifier and
<strong>not</strong> the signed Evidence Bundle.</p>

<h2>Capsule</h2>
<table>
<tr><th>Run ID</th><td><code>{{ view.capsule.run_id }}</code></td></tr>
<tr><th>Capture mode</th><td>{{ view.capsule.capture_mode }}</td></tr>
<tr><th>Started</th><td>{{ view.capsule.started_at }}</td></tr>
<tr><th>Finished</th><td>{{ view.capsule.finished_at }}</td></tr>
{% if view.capsule.agent_id is defined %}<tr><th>Agent</th>
<td><code>{{ view.capsule.agent_id }}</code></td></tr>
{% endif %}{% if view.capsule.capsule_hash is defined %}<tr><th>Capsule hash</th>
<td><code>{{ view.capsule.capsule_hash }}</code></td></tr>
{% endif %}</table>

<h2>Model calls
{%- if "model-calls.jsonl" not in skipped %} ({{ view.model_calls | length }}){% endif %}</h2>
{% if "model-calls.jsonl" in skipped %}<p class="none">{{ not_read }}</p>
{% elif view.model_calls %}<table>
<tr><th>ID</th><th>Model</th><th>Status</th>
<th>Input tokens</th><th>Output tokens</th><th>Latency (ms)</th></tr>
{% for c in view.model_calls %}<tr>
<td><code>{{ c.model_call_id }}</code></td>
<td>{{ c.model }}</td>
<td>{{ c.status }}</td>
<td>{{ c.input_tokens if c.input_tokens is not none else "—" }}</td>
<td>{{ c.output_tokens if c.output_tokens is not none else "—" }}</td>
<td>{{ c.latency_ms if c.latency_ms is not none else "—" }}</td>
</tr>
{% endfor %}</table>{% else %}<p class="none">none recorded</p>{% endif %}

<h2>Tool calls
{%- if "tool-calls.jsonl" not in skipped %} ({{ view.tool_calls | length }}){% endif %}</h2>
{% if "tool-calls.jsonl" in skipped %}<p class="none">{{ not_read }}</p>
{% elif view.tool_calls %}<table>
<tr><th>ID</th><th>Tool</th><th>Mutation class</th><th>Status</th><th>Duration (ms)</th></tr>
{% for c in view.tool_calls %}<tr>
<td><code>{{ c.tool_call_id }}</code></td>
<td>{{ c.tool_name }}</td>
<td>{{ c.mutation_class }}</td>
<td>{{ c.status }}</td>
<td>{{ c.duration_ms if c.duration_ms is not none else "—" }}</td>
</tr>
{% endfor %}</table>{% else %}<p class="none">none recorded</p>{% endif %}

<h2>Eval scores{% if "scores.jsonl" not in skipped %} ({{ view.scores | length }}){% endif %}</h2>
{% if "scores.jsonl" in skipped %}<p class="none">{{ not_read }}</p>
{% elif view.scores %}<table>
<tr><th>Suite / metric</th><th>Value</th><th>Origin</th></tr>
{% for s in view.scores %}<tr>
<td>{{ s.suite }}</td>
<td>{{ s.value if s.value is not none else "—" }}</td>
<td>{% if s.imported %}imported{% if s.source %} ({{ s.source }}){% endif %}
{%- else %}—{% endif %}</td>
</tr>
{% endfor %}</table>
{%- if imported_note %}<p>{{ imported_note }}.</p>{% endif %}
{%- else %}<p class="none">none recorded</p>{% endif %}

<h2>Lineage references</h2>
{% if "lineage.jsonl" in skipped %}<p class="none">{{ not_read }}</p>
{% elif view.lineage_refs.nodes %}<table>
<tr><th>From</th><th>Type</th><th>To</th></tr>
{% for e in view.lineage_refs.edges %}<tr>
<td><code>{{ e['from'] }}</code></td>
<td>{{ e.type }}</td>
<td><code>{{ e.to }}</code></td>
</tr>
{% endfor %}</table>
<p>Nodes:
{% for n in view.lineage_refs.nodes %}<code>{{ n }}</code>{{ ", " if not loop.last }}
{%- endfor %}</p>
{% else %}<p class="none">none recorded</p>{% endif %}

<footer>
Generated by {{ view.generator.name }} {{ view.generator.version }} at
{{ view.generated_at }} · CapsuleView schema {{ view.schema_version }} ·
self-contained offline page (ADR-0140) — the embedded summary data is in the
<code>capsule-view-data</code> block below (View Source).
</footer>

<script type="application/json" id="capsule-view-data">
{{ view_json }}
</script>
</body>
</html>
"""


_NOT_READ = "not read — see the note at the top of this page"


def render_capsule_view_html(view: dict[str, Any], *, skipped: Collection[str] = ()) -> str:
    """Render a ``CapsuleView`` dict as the self-contained HTML page.

    *skipped* names the section files that could not be read; those sections say
    so instead of "none recorded".
    """
    env = Environment(autoescape=True)
    template = env.from_string(_TEMPLATE)
    page_title = view.get("title") or f"Capsule {view['capsule']['run_id']}"
    # JSON-escape every "<" (unicode escape u003c) so the embedded payload can
    # never close the <script> block early or introduce markup; it stays valid JSON.
    view_json = json.dumps(view, indent=2, ensure_ascii=False).replace("<", "\\u003c")
    imported = sum(
        bool(s.get("imported")) and s.get("source") == ScoreSource.HUMAN.value
        for s in view.get("scores", [])
    )
    return template.render(
        view=view,
        imported_note=imported_human_note(imported) if imported else "",
        page_title=page_title,
        view_json=Markup(view_json),
        skipped=skipped,
        not_read=_NOT_READ,
    )


@sealed_export()
def export_capsule_html(
    capsule_dir: str | Path,
    output: str | Path,
    *,
    title: str | None = None,
    chosen: bool = True,
) -> tuple[Path, list[str]]:
    """Project *capsule_dir* and write the single self-contained HTML file.

    *chosen* is ``False`` for a default *output*: nothing is written through a
    link or a hard link there.

    Returns ``(written_path, warnings)``; read-only on the capsule, never
    blocks on partially readable sections (ADR-0140 D6).
    """
    result = build_capsule_view(capsule_dir, title=title)
    out_path = Path(output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    page = render_capsule_view_html(result.view, skipped=result.skipped)
    _write_page(out_path, page, chosen=chosen)
    return out_path, result.warnings


def _write_page(out_path: Path, page: str, *, chosen: bool = True) -> None:
    """Write *page*, leaving an earlier export as it was when the write fails.

    A lone surrogate (half an emoji in captured text, or an argument that is not
    UTF-8) cannot be encoded. It is written as ``\\udXXX``, which the embedded
    JSON reads back as the same string.
    """
    from novafabric.capsule._manifest_write import check_export_target  # noqa: PLC0415

    check_export_target(out_path)
    data = page.encode("utf-8", errors="backslashreplace")
    if chosen:
        # A link, pipe or /dev/stdout is written through, not replaced by a file.
        if out_path.is_symlink() or (out_path.exists() and not out_path.is_file()):
            out_path.write_bytes(data)
            return
    elif os.path.lexists(out_path):
        old = out_path.lstat()
        # A link or a hard link at the default name: nothing is written through it.
        if not (stat.S_ISREG(old.st_mode) and old.st_nlink == 1):
            publish_bytes(out_path, data, chosen=False)
            return
    mode = stat.S_IMODE(out_path.stat().st_mode) if out_path.exists() else None
    atomic_write_bytes(out_path, data, mode=mode)

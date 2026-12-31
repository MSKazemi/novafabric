/**
 * Runs saved views — ADR-0232 D4 (experimental): "a saved view is the URL,
 * promoted" into an ADR-0130 `nova view`.
 *
 * When the server offers `/api/views`, saving writes a real NovaFabric saved
 * view (`.novafabric/views/<id>.yaml`) that `nova view show|run` reads, and the
 * list shows every view the Runs view can reproduce — including ones saved
 * from the CLI. A view whose query has no filter-bar form is listed disabled,
 * with the reason. Free-text search is not saved: it is not expressible in
 * `nova query`.
 *
 * When `/api/views` is unavailable (an older server, or no write access) the
 * bar falls back to browser-local views (`localStorage`, E2) and says so.
 * Views saved locally before this existed stay visible, marked *local*.
 */
import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { api, type RunsViewState, type ServerSavedView } from '../../../../lib/api';
import { useSavedViews } from '../../../../lib/savedViews';
import type { RunSort, StatusFilter } from './types';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import { FEATURE_CAPABILITY } from '../../../../lib/featureGate';
import { useActionAvailability } from '../../../ui/ActionGateNote';
import SavedViewDetails, { idWithheld, viewsDirNote, viewsDirOption } from './SavedViewDetails';
import PartNotice from '../../../ui/PartNotice';
import CliEquivalent from '@/components/ui/CliEquivalent';
import ConfirmDialog from '@/components/ui/ConfirmDialog';
import { novaCommand, orPlaceholder, placeholder } from '../../../../lib/shell';

/** The shape the pre-D4 local views stored (E2). */
export interface LocalRunsView {
  search: string;
  statusFilter: StatusFilter;
  sort: RunSort;
  since: string;
  until: string;
  filter?: string;
  scope?: string;
}

type ServerState =
  | { kind: 'loading' }
  | { kind: 'ok'; views: ServerSavedView[]; viewsDir: string; more: string | null }
  | { kind: 'unavailable'; reason: string };

const pill = 'inline-flex items-stretch rounded border border-[var(--color-border)] overflow-hidden text-[10px]';
/** A small control of a pill: at least 24 x 24 CSS px (WCAG 2.2, 2.5.8). */
const pillControl = 'inline-flex min-h-6 min-w-6 items-center justify-center px-1.5 py-0.5 border-l border-[var(--color-border)]';

export default function RunsSavedViewsBar({
  current,
  onApply,
}: {
  current: LocalRunsView;
  onApply: (v: LocalRunsView) => void;
}) {
  const local = useSavedViews<LocalRunsView>('runs');
  const [server, setServer] = useState<ServerState>({ kind: 'loading' });
  const [name, setName] = useState('');
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ tone: 'error' | 'info'; text: string } | null>(null);
  // The server view whose record is open (`nova view show`), by id; one at a time.
  const [shownId, setShownId] = useState<string | null>(null);
  const detailsId = useId();
  // A server view is a file that others read too, so deleting one is asked first.
  const [deleting, setDeleting] = useState<ServerSavedView | null>(null);
  const nameRef = useRef<HTMLInputElement>(null);

  // #283: when /api/version says /api/views is not mounted, saving and
  // deleting server views are not offered at all (no call to an absent route):
  // the bar goes straight to browser-local views and names the CLI command.
  const viewsGate = useActionAvailability(FEATURE_CAPABILITY.savedViews);
  // A list read started before the gate closed must not overwrite its reason.
  const gateOpen = useRef(viewsGate.enabled);
  gateOpen.current = viewsGate.enabled;

  const reload = useCallback(() => {
    if (typeof api.listSavedViews !== 'function') {
      setServer({ kind: 'unavailable', reason: 'this dashboard build has no server views' });
      return;
    }
    api.listSavedViews()
      .then(r => { if (gateOpen.current) setServer({
        kind: 'ok',
        views: r.views,
        viewsDir: r.views_dir,
        more: r.truncated ? (r.warnings.at(-1) ?? 'not every saved view is listed') : null,
      }); })
      .catch(e => { if (gateOpen.current) setServer({ kind: 'unavailable', reason: (e as Error).message }); });
  }, []);

  useEffect(() => {
    if (viewsGate.enabled) reload();
    else setServer({ kind: 'unavailable', reason: viewsGate.reason ?? 'this server does not serve saved views' });
  }, [reload, viewsGate.enabled, viewsGate.reason]);

  const state: RunsViewState = {
    f: current.filter ?? '',
    scope: (current.scope === 'root' || current.scope === 'tree') ? current.scope : 'node',
    since: current.since,
    until: current.until,
    status: current.statusFilter,
    sort: current.sort,
  };

  const save = async () => {
    const trimmed = name.trim();
    // Until the list has answered, where the view would go is not known.
    if (!trimmed || server.kind === 'loading') return;
    setMessage(null);
    if (server.kind !== 'ok') {
      local.save(trimmed, current);
      setName('');
      return;
    }
    setBusy(true);
    try {
      const exists = server.views.some(v => v.name === trimmed);
      await api.saveView(trimmed, state, exists);
      setName('');
      setMessage({
        tone: 'info',
        text: current.search.trim()
          ? 'Saved as a nova view — the search text is not part of a saved view (nova query cannot express it).'
          : 'Saved as a nova view.',
      });
      reload();
    } catch (e) {
      setMessage({ tone: 'error', text: (e as Error).message });
    } finally {
      setBusy(false);
    }
  };

  const canSave = !!name.trim() && !busy && server.kind !== 'loading';

  const applyServer = (v: ServerSavedView) => {
    if (!v.dashboard) return;
    onApply({
      search: '',
      statusFilter: (v.dashboard.status as StatusFilter) ?? 'all',
      sort: v.dashboard.sort,
      since: v.dashboard.since,
      until: v.dashboard.until,
      filter: v.dashboard.f,
      scope: v.dashboard.scope,
    });
  };

  const removeServer = async (v: ServerSavedView) => {
    setMessage(null);
    try {
      await api.deleteView(v.view_id);
      setMessage({ tone: 'info', text: `Deleted view "${v.name}".` });
      reload();
    } catch (e) {
      setMessage({ tone: 'error', text: (e as Error).message });
      // The list is out of date: the view is gone, or the server restarted and a
      // stand-in id changed with it.
      if ((e as { status?: unknown }).status === 404) reload();
    }
  };

  // A view that left the list (deleted here or elsewhere) has no record to show.
  const shown = server.kind === 'ok' ? server.views.find(v => v.view_id === shownId) ?? null : null;

  return (
    <div className="space-y-1" data-testid="runs-saved-views">
      <div className="flex items-center gap-1.5 flex-wrap">
        <span className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">
          Views:
        </span>
        {server.kind === 'ok' && server.views.map(v => (
          <span key={`s:${v.view_id}`} className={pill} data-testid="server-view">
            <button
              type="button"
              onClick={() => applyServer(v)}
              disabled={!v.dashboard}
              title={v.dashboard
                ? (idWithheld(v) ? `Apply saved view "${v.name}"` : `Apply nova view "${v.view_id}" — ${novaCommand('nova view run', { args: [v.view_id], options: [viewsDirOption(server.viewsDir)] })}`)
                : (v.dashboard_unavailable_reason ?? 'not expressible in the Runs view')}
              className="min-h-6 px-2 py-0.5 font-mono text-[var(--color-text-muted)] hover:text-[var(--color-text)] hover:bg-[var(--color-bg-sunken)] disabled:opacity-40 disabled:cursor-not-allowed"
            >{v.name}</button>
            <button
              type="button"
              onClick={() => setShownId(shownId === v.view_id ? null : v.view_id)}
              aria-expanded={shownId === v.view_id}
              aria-controls={shownId === v.view_id ? detailsId : undefined}
              aria-label={`Show view ${v.name}`}
              title={idWithheld(v) ? `What view "${v.name}" stores` : `What nova view "${v.view_id}" stores (nova view show)`}
              className={`${pillControl} font-mono text-[var(--color-text-faint)] hover:text-[var(--color-text)] hover:bg-[var(--color-bg-sunken)]`}
            >{shownId === v.view_id ? '▾' : '▸'}</button>
            <button
              type="button"
              onClick={() => setDeleting(v)}
              title={idWithheld(v) ? `Delete view "${v.name}"` : `Delete view "${v.name}". CLI equivalent: ${novaCommand('nova view rm', { args: [v.view_id], options: [viewsDirOption(server.viewsDir)] })}`}
              aria-label={`Delete view ${v.name}`}
              className={`${pillControl} text-[var(--color-text-faint)] hover:text-[var(--color-status-failure)]`}
            >×</button>
          </span>
        ))}
        {local.views.map(v => (
          <span key={`l:${v.name}`} className={pill} data-testid="local-view">
            <button
              type="button"
              onClick={() => onApply(v.value)}
              title={`Apply browser-local view "${v.name}"`}
              className="min-h-6 px-2 py-0.5 font-mono text-[var(--color-text-muted)] hover:text-[var(--color-text)] hover:bg-[var(--color-bg-sunken)]"
            >{v.name}<span className="ml-1 text-[var(--color-text-faint)]">local</span></button>
            <button
              type="button"
              onClick={() => local.remove(v.name)}
              aria-label={`Delete local view ${v.name}`}
              className={`${pillControl} text-[var(--color-text-faint)] hover:text-[var(--color-status-failure)]`}
            >×</button>
          </span>
        ))}
        {/* A cut list proves nothing about the views it left out: no "none saved" then. */}
        {(server.kind !== 'ok' || (server.views.length === 0 && !server.more)) && local.views.length === 0 && (
          <span className="text-[10px] text-[var(--color-text-faint)] italic">
            {server.kind === 'loading' ? 'loading…' : server.kind === 'ok' ? 'none saved' : 'none saved in this browser'}
          </span>
        )}
        <input
          ref={nameRef}
          value={name}
          onChange={e => setName(e.target.value)}
          onKeyDown={e => e.key === 'Enter' && void save()}
          placeholder="save current as…"
          aria-label="Saved view name"
          className={`${FIELD_EDGE} text-[10px] font-mono rounded bg-[var(--color-bg-sunken)] px-2 py-0.5 w-32 focus:outline-none`}
        />
        <button
          type="button"
          onClick={() => void save()}
          disabled={!canSave}
          title={server.kind === 'ok' ? 'Save as a NovaFabric saved view (nova view)' : 'Save in this browser'}
          className={clsx(
            'text-[10px] font-mono px-2 py-0.5 rounded border transition-colors',
            canSave
              ? 'border-[var(--color-accent)] text-[var(--color-accent)] hover:bg-[var(--color-accent)] hover:text-[var(--color-accent-fg)]'
              : 'border-[var(--color-border)] text-[var(--color-text-faint)] cursor-not-allowed',
          )}
        >Save</button>
      </div>
      {deleting && (
        <ConfirmDialog
          title={`Delete view "${deleting.name}"?`}
          body="The saved view is removed from the server, for everyone who uses it."
          confirmLabel="Delete"
          tone="danger"
          onConfirm={() => {
            const v = deleting;
            setDeleting(null);
            // The button that opened the dialog leaves with its view.
            void removeServer(v).then(() => nameRef.current?.focus());
          }}
          onCancel={() => setDeleting(null)}
        />
      )}
      {server.kind === 'ok' && name.trim() && (
        <CliEquivalent
          command={novaCommand('nova view save', {
            args: [orPlaceholder(name.trim(), 'name')],
            options: [
              ['--select', 'count()'],
              state.f || state.status !== 'all' ? ['--where', placeholder('predicates')] : null,
              state.since ? ['--since', state.since] : null,
              state.until ? ['--until', state.until] : null,
              server.views.some(v => v.name === name.trim()) && '--force',
              viewsDirOption(server.viewsDir),
            ],
          })}
          note={[
            state.scope !== 'node' && `the ${state.scope} scope needs --query-file`,
            viewsDirNote(server.viewsDir),
          ].filter(Boolean).join('; ') || undefined}
        />
      )}
      {server.kind === 'ok' && shown && <SavedViewDetails view={shown} viewsDir={server.viewsDir} id={detailsId} />}
      {server.kind === 'ok' && server.more && (
        <PartNotice role="note" testId="saved-views-part" shown="Partial:">{server.more}.</PartNotice>
      )}
      {server.kind === 'unavailable' && (
        <p className="text-[10px] text-[var(--color-text-faint)]" data-testid="views-local-fallback">
          Saving in this browser only — server saved views unavailable ({server.reason}).
          {!viewsGate.enabled && viewsGate.cli && (
            <>
              {' '}CLI equivalent: <code className="font-mono text-[var(--color-text-muted)]">{viewsGate.cli}</code>
            </>
          )}
        </p>
      )}
      {message && (
        <p
          role={message.tone === 'error' ? 'alert' : 'status'}
          className={clsx('text-[10px]', message.tone === 'error' ? 'text-[var(--color-status-failure)]' : 'text-[var(--color-text-muted)]')}
        >{message.text}</p>
      )}
    </div>
  );
}

/**
 * The record of one saved view, as `nova view show <id>` prints it, from what the list
 * (`GET /api/views`) already holds: no request is made here. An absent value is said as
 * absent. The reason a view cannot be applied to the run list is text, not a tooltip.
 */
import type { ServerSavedView } from '../../../../lib/api';
import { novaCommand, pathWord, placeholder, type CommandOption } from '../../../../lib/shell';
import CopyButton from '../../../ui/CopyButton';

/**
 * `nova view` reads `./.novafabric/views` of the current directory unless it is told the
 * folder. The server names it whole to some credentials and by its last part to others,
 * which does not say where it is.
 */
export function viewsDirOption(viewsDir: string): CommandOption {
  return ['--views-dir', namesFolder(viewsDir) ? pathWord(viewsDir) : placeholder('views_dir')];
}

const namesFolder = (dir: string) => dir.startsWith('/') || dir.startsWith('~/');

/** What the gap in a command stands for, when the command has one. */
export function viewsDirNote(viewsDir: string): string | undefined {
  return namesFolder(viewsDir) ? undefined : "<views_dir> is the server's views folder";
}

/** The same record in a terminal. */
export function viewShowCommand(viewId: string, viewsDir: string): string {
  return novaCommand('nova view show', { args: [viewId], options: [viewsDirOption(viewsDir)] });
}

/**
 * The server withheld the view's id from this credential and sent a stand-in, which
 * `nova view` does not know.
 */
export function idWithheld(view: ServerSavedView): boolean {
  return view.cli_equivalent === '[REDACTED]';
}

/** Removing the record in a terminal. */
export function viewRemoveCommand(viewId: string, viewsDir: string): string {
  return novaCommand('nova view rm', { args: [viewId], options: [viewsDirOption(viewsDir)] });
}

/** An ISO time as `YYYY-MM-DD HH:MM:SS UTC`; a value that is not a time is shown as it is. */
function at(iso: string): string {
  const ms = Date.parse(iso);
  if (Number.isNaN(ms)) return iso;
  return new Date(ms).toISOString().replace('T', ' ').replace(/\.\d+Z$/, ' UTC');
}

export default function SavedViewDetails({ view, viewsDir, id }: { view: ServerSavedView; viewsDir: string; id: string }) {
  const command = viewShowCommand(view.view_id, viewsDir);
  const remove = viewRemoveCommand(view.view_id, viewsDir);
  const rows: Array<[string, string, boolean?]> = [
    ['Id', view.view_id, true],
    ['Name', view.name],
    ['Description', view.description?.trim() ? view.description : 'No description'],
    ['Tags', view.tags.length ? view.tags.join(', ') : 'No tags'],
    ['Created', view.created_at ? at(view.created_at) : 'Not recorded', true],
    ['Updated', view.updated_at ? at(view.updated_at) : 'Never updated', true],
    ['Hash', view.view_hash, true],
    [
      'In the run list',
      view.dashboard
        ? 'Can be applied to the run list'
        : `Cannot be applied to the run list: ${view.dashboard_unavailable_reason ?? 'its query has no form in the filter bar'}`,
    ],
  ];
  return (
    <section
      id={id}
      role="region"
      aria-label={`Saved view ${view.name}`}
      className="rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] px-2 py-2 space-y-2 text-[10px]"
    >
      <dl className="grid grid-cols-[auto_1fr] gap-x-2 gap-y-0.5 text-[var(--color-text-muted)]">
        {rows.map(([label, value, mono]) => (
          <div key={label} className="contents">
            <dt>{label}</dt>
            <dd className={`${mono ? 'font-mono ' : ''}text-[var(--color-text)] [overflow-wrap:anywhere]`}>{value}</dd>
          </div>
        ))}
      </dl>
      <div>
        <p className="mb-0.5 text-[var(--color-text-muted)]">Stored query</p>
        <pre
          data-testid="saved-view-query"
          tabIndex={0}
          aria-label={`Stored query of ${view.name}`}
          className="max-h-40 overflow-auto rounded border border-[var(--color-border)] bg-[var(--color-bg)] p-1.5 font-mono text-[var(--color-text)] whitespace-pre-wrap [overflow-wrap:anywhere] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--color-accent)]"
        >{JSON.stringify(view.query, null, 2)}</pre>
      </div>
      {idWithheld(view) ? (
        <p className="text-[var(--color-text-faint)]">
          The stored id of this view is withheld for this credential, so there is no command to copy.
          Where the view is stored, <code className="font-mono">nova view list</code> shows the id.
        </p>
      ) : (
        <>
          <div className="flex flex-wrap items-start gap-1.5">
            <code data-testid="saved-view-command" className="flex-1 min-w-0 font-mono text-[var(--color-text)] [overflow-wrap:anywhere]">{command}</code>
            <CopyButton text={command} label="Copy command" />
          </div>
          <p className="text-[var(--color-text-faint)]">
            In a terminal the command also prints the display settings, who created the view and its file.
          </p>
          <p className="text-[var(--color-text-muted)]">To delete it in a terminal:</p>
          <div className="flex flex-wrap items-start gap-1.5">
            <code data-testid="saved-view-remove-command" className="flex-1 min-w-0 font-mono text-[var(--color-text)] [overflow-wrap:anywhere]">{remove}</code>
            <CopyButton text={remove} label="Copy delete command" />
          </div>
          {viewsDirNote(viewsDir) && <p className="text-[var(--color-text-faint)]">{viewsDirNote(viewsDir)}.</p>}
        </>
      )}
    </section>
  );
}

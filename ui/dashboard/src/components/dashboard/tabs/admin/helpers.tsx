// Shared chrome for the Admin tab panels — section heading, panel card,
// confirm dialog, CLI-reference row. Extracted verbatim from AdminTab.tsx
// (dashboard-modernization split).
import { Fragment } from 'react';
import { clsx } from 'clsx';
import BaseConfirmDialog from '../../../ui/ConfirmDialog';
import CopyButton from '../../../ui/CopyButton';

export function SectionHeading({ children }: { children: React.ReactNode }) {
  return (
    <h2 className="text-[11px] font-semibold uppercase tracking-widest text-[var(--color-text-faint)] mb-3">
      {children}
    </h2>
  );
}

export function Panel({ children, className }: { children: React.ReactNode; className?: string }) {
  return (
    <div
      className={clsx(
        'rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4',
        className,
      )}
    >
      {children}
    </div>
  );
}

/** The dashboard's confirm dialog (role, focus trap, Escape, focus return) with a plain message. */
export function ConfirmDialog({
  message,
  danger,
  ...rest
}: {
  title: string;
  message: string;
  confirmLabel: string;
  /** The request is running: the dialog stays open and cannot be closed. */
  pending?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
  danger?: boolean;
}) {
  return <BaseConfirmDialog {...rest} tone={danger ? 'danger' : 'default'} body={<p>{message}</p>} />;
}

/** A browser may break a line after `--`, which reads as another command: an option stays whole. */
function CommandText({ command }: { command: string }) {
  return command.split(' ').map((word, i) => (
    <Fragment key={i}>
      {i > 0 && ' '}
      {word.startsWith('--') ? <span className="whitespace-nowrap">{word}</span> : word}
    </Fragment>
  ));
}

/** The server's own name for the database that holds the runs index and the role assignments. */
export function RegistryDb({ what }: { what: string }) {
  return (
    <>
      {what} in the server's registry database: <code className="font-mono">$NOVAFABRIC_HOME/registry.db</code>,
      unless the server is set to use another file.
    </>
  );
}

/**
 * Asks before a panel writes: the command that does the same, what changes, and where it is
 * written. The routes behind these panels do not ask for a confirmation themselves, so the
 * dialog guards this page only and must not claim more.
 */
export function WriteConfirmDialog({
  command,
  changes,
  writtenTo,
  ...rest
}: {
  title: string;
  command: string;
  changes: React.ReactNode;
  writtenTo: React.ReactNode;
  confirmLabel: string;
  tone?: 'default' | 'danger';
  /** The request is running: the dialog stays open and cannot be closed. */
  pending: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  const term = 'text-xs font-medium text-[var(--color-text)]';
  return (
    <BaseConfirmDialog
      {...rest}
      body={
        <dl className="space-y-3 text-xs [overflow-wrap:anywhere]">
          <div className="space-y-1">
            <dt className={term}>What changes</dt>
            <dd className="space-y-1">{changes}</dd>
          </div>
          <div className="space-y-1">
            <dt className={term}>Written to</dt>
            <dd className="space-y-1">{writtenTo}</dd>
          </div>
          <div className="space-y-1">
            <dt className={term}>Same action in a terminal</dt>
            <dd>
              <code className="block rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] px-3 py-2 font-mono text-[11px]">
                <CommandText command={command} />
              </code>
            </dd>
          </div>
        </dl>
      }
    />
  );
}

export function CliRefRow({ cmd, label }: { cmd: string; label: string }) {
  return (
    <div className="space-y-1">
      <p className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">{label}</p>
      <div className="relative rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] pl-3 py-2 pr-24">
        <code className="text-[11px] font-mono text-[var(--color-text-muted)] break-all">{cmd}</code>
        <div className="absolute top-1.5 right-1.5">
          <CopyButton text={cmd} label="copy" />
        </div>
      </div>
    </div>
  );
}

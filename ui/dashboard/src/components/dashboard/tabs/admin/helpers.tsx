// Shared chrome for the Admin tab panels — section heading, panel card,
// confirm dialog, CLI-reference row. Extracted verbatim from AdminTab.tsx
// (dashboard-modernization split).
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

export function CliRefRow({ cmd, label }: { cmd: string; label: string }) {
  return (
    <div className="space-y-1">
      <p className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">{label}</p>
      <div className="relative rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] px-3 py-2 pr-16">
        <code className="text-[11px] font-mono text-[var(--color-text-muted)] break-all">{cmd}</code>
        <div className="absolute top-1.5 right-1.5">
          <CopyButton text={cmd} label="copy" />
        </div>
      </div>
    </div>
  );
}

import type { ReactNode } from 'react';
import CopyButton from './CopyButton';

/** The terminal line that does what the action beside it does. */
export default function CliEquivalent({ command, note }: { command: string; note?: string }) {
  return (
    <div className="flex flex-wrap items-center gap-1.5 text-[10px] text-[var(--color-text-faint)]">
      <span>CLI equivalent{note ? ` (${note})` : ''}:</span>
      <code className="min-w-0 font-mono text-[var(--color-text-muted)] [overflow-wrap:anywhere]">{command}</code>
      <CopyButton text={command} label="Copy command" />
    </div>
  );
}

/** For an action that no `nova` command matches; `children` says what it does, or what is closest. */
export function NoCliCommand({ children }: { children: ReactNode }) {
  return <p className="text-[10px] text-[var(--color-text-faint)]">No CLI command {children}</p>;
}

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

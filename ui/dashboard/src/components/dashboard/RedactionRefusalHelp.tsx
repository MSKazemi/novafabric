/**
 * What to do after the redaction check refused an export. The console has no override:
 * waiving the check is a deliberate step on the command line, after a look at the proof.
 */
import CopyButton from '../ui/CopyButton';

export default function RedactionRefusalHelp({ command }: { command: string }) {
  return (
    <div className="space-y-1 text-[10px] text-[var(--color-text-muted)]">
      <p>
        The console cannot override this check. Review the capsule&apos;s{' '}
        <code className="font-mono">redaction-proof.json</code> first. To export it anyway, run this on the
        server host:
      </p>
      <div className="flex items-start gap-2">
        <code className="flex-1 min-w-0 font-mono break-all px-2 py-1 bg-[var(--color-bg-sunken)] rounded border border-[var(--color-border)]">
          {command}
        </code>
        <CopyButton text={command} label="Override command" />
      </div>
    </div>
  );
}

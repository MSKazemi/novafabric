/** The result box of one run-level check, headed by its title and the run it is about. */
export default function ResultCard({ title, runId, children }: { title: string; runId: string; children: React.ReactNode }) {
  return (
    <div className="rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] p-3 text-xs space-y-1">
      <div className="text-[10px] uppercase tracking-wider text-[var(--color-text-faint)]">
        {title} <span className="normal-case font-mono">· run {runId}</span>
      </div>
      {children}
    </div>
  );
}

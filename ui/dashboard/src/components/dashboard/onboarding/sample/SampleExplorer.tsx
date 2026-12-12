import { useEffect, useId, useRef, useState } from 'react';
import { SAMPLE_RUNS, type SampleRun } from './sampleData';

interface SampleExplorerProps {
  /** Leave sample mode and return to the first-run guide. */
  onExit: () => void;
}

const FOCUS_RING =
  'focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-accent)]';
const BUTTON =
  `rounded border border-[var(--color-border-strong)] bg-[var(--color-bg)] px-3 py-1.5 text-xs font-medium text-[var(--color-text)] hover:bg-[var(--color-bg-sunken)] ${FOCUS_RING}`;
const CELL = 'px-2 py-1 text-left align-top';

/**
 * The text tag every sample record carries. Text, not colour, so it is announced and printed.
 * `decorative` hides it from assistive technology where the surrounding text already says
 * "Sample" (the banner heading), so the accessible name is not "Sample Sample mode…".
 */
function SampleTag({ decorative = false }: { decorative?: boolean }) {
  return (
    <span
      data-sample-tag=""
      aria-hidden={decorative || undefined}
      className="inline-block shrink-0 rounded border border-[var(--color-status-pending)] bg-[var(--color-pending-tint)] px-1.5 py-px text-2xs font-semibold uppercase tracking-wide text-[var(--color-text)]"
    >
      Sample
    </span>
  );
}

function seconds(ms: number): string {
  return `${(ms / 1000).toFixed(1)} s`;
}

function RunDetail({ run, headingId }: { run: SampleRun; headingId: string }) {
  return (
    <section aria-labelledby={headingId} data-testid="sample-run-detail" className="space-y-3">
      <h3 id={headingId} className="flex flex-wrap items-center gap-2 text-sm font-semibold text-[var(--color-text)]">
        <SampleTag />
        <span className="font-mono">{run.id}</span>
      </h3>
      <p className="text-xs text-[var(--color-text-muted)]">{run.summary}</p>
      <dl className="grid grid-cols-[max-content_minmax(0,1fr)] gap-x-3 gap-y-1 text-xs">
        <dt className="text-[var(--color-text-muted)]">Command</dt>
        <dd className="font-mono break-all text-[var(--color-text)]">{run.command}</dd>
        <dt className="text-[var(--color-text-muted)]">Status</dt>
        <dd className="text-[var(--color-text)]">{run.status} (exit code {run.exitCode})</dd>
        <dt className="text-[var(--color-text-muted)]">Duration</dt>
        <dd className="text-[var(--color-text)]">{seconds(run.durationMs)}</dd>
        <dt className="text-[var(--color-text-muted)]">Verification</dt>
        <dd className="text-[var(--color-text)]">
          None. Sample data has no capsule on disk, no seal and no signature, so there is nothing to verify.
        </dd>
      </dl>

      <div className="overflow-x-auto" tabIndex={0} role="region" aria-label="Sample model calls">
        <table className="w-full min-w-[28rem] border-collapse text-xs">
          <caption className="mb-1 text-left text-xs font-medium text-[var(--color-text)]">
            Model calls in {run.id} (sample)
          </caption>
          <thead className="text-[var(--color-text-muted)]">
            <tr>
              <th scope="col" className={CELL}>Data</th>
              <th scope="col" className={CELL}>Call</th>
              <th scope="col" className={CELL}>Model</th>
              <th scope="col" className={CELL}>Latency</th>
              <th scope="col" className={CELL}>Tokens in / out</th>
            </tr>
          </thead>
          <tbody>
            {run.modelCalls.map((c) => (
              <tr key={c.id} className="border-t border-[var(--color-border)]">
                <td className={CELL}><SampleTag /></td>
                <td className={`${CELL} font-mono`}>{c.id}</td>
                <td className={`${CELL} font-mono`}>{c.model}</td>
                <td className={CELL}>{seconds(c.latencyMs)}</td>
                <td className={CELL}>{c.inputTokens} / {c.outputTokens}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="overflow-x-auto" tabIndex={0} role="region" aria-label="Sample tool calls">
        <table className="w-full min-w-[28rem] border-collapse text-xs">
          <caption className="mb-1 text-left text-xs font-medium text-[var(--color-text)]">
            Tool calls in {run.id} (sample)
          </caption>
          <thead className="text-[var(--color-text-muted)]">
            <tr>
              <th scope="col" className={CELL}>Data</th>
              <th scope="col" className={CELL}>Call</th>
              <th scope="col" className={CELL}>Tool</th>
              <th scope="col" className={CELL}>Changes state</th>
              <th scope="col" className={CELL}>Outcome</th>
            </tr>
          </thead>
          <tbody>
            {run.toolCalls.map((c) => (
              <tr key={c.id} className="border-t border-[var(--color-border)]">
                <td className={CELL}><SampleTag /></td>
                <td className={`${CELL} font-mono`}>{c.id}</td>
                <td className={`${CELL} font-mono`}>{c.tool}</td>
                <td className={CELL}>{c.mutating ? 'yes' : 'no'}</td>
                <td className={CELL}>{c.outcome}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

/**
 * Labelled sample mode for a first-time user with no runs (#265). Lazily loaded by the
 * first-run guide, so neither this view nor its synthetic data is in the main bundle.
 *
 * Client-only and self-contained: it renders the static records in `sampleData.ts` and
 * nothing else. It makes no request, never hands a sample record to the run store, the
 * statistics, the evidence cart or an export, and offers no export, download, seal or
 * verify action. A persistent banner names the mode and leaves it in one click.
 */
export default function SampleExplorer({ onExit }: SampleExplorerProps) {
  const ids = { banner: useId(), runs: useId(), detail: useId() };
  const bannerHeading = useRef<HTMLHeadingElement>(null);
  const [selectedId, setSelectedId] = useState(SAMPLE_RUNS[0].id);
  const selected = SAMPLE_RUNS.find((r) => r.id === selectedId) ?? SAMPLE_RUNS[0];

  // Entering the mode moves focus to the banner, so a screen reader announces it first.
  useEffect(() => { bannerHeading.current?.focus(); }, []);

  return (
    <div data-testid="sample-mode" className="mb-4 rounded-lg border-2 border-dashed border-[var(--color-status-pending)] bg-[var(--color-bg-raised)]">
      <section
        aria-labelledby={ids.banner}
        data-testid="sample-mode-banner"
        className="sticky top-0 z-10 flex flex-wrap items-start justify-between gap-3 rounded-t-lg border-b border-[var(--color-status-pending)] bg-[var(--color-pending-tint)] p-3 sm:p-4"
      >
        <div className="min-w-0 flex-1 space-y-1">
          <h2
            id={ids.banner}
            ref={bannerHeading}
            tabIndex={-1}
            className="flex flex-wrap items-center gap-2 text-sm font-semibold text-[var(--color-text)] focus:outline-none"
          >
            <SampleTag decorative />
            Sample mode: synthetic data, not your runs
          </h2>
          <p className="text-xs leading-relaxed text-[var(--color-text)]">
            Everything inside this dashed frame is made-up sample data that ships with the dashboard. It was not captured on
            your system, is not stored on the server, is not counted in any dashboard statistic, cannot be exported or added to
            an evidence bundle, and has no seal or signature to verify.
          </p>
        </div>
        <button type="button" onClick={onExit} className={BUTTON}>
          Leave sample mode
        </button>
      </section>

      {/* grid-cols-1 (minmax(0,1fr)), not an implicit auto column: the call tables' 28rem
          minimum would otherwise widen the column past a 390px screen instead of scrolling
          inside their own overflow box. */}
      <div className="grid grid-cols-1 gap-4 p-3 sm:p-4 md:grid-cols-[minmax(0,16rem)_minmax(0,1fr)]">
        <section aria-labelledby={ids.runs} className="space-y-2">
          <h3 id={ids.runs} className="text-sm font-medium text-[var(--color-text)]">Sample runs</h3>
          <ul className="space-y-1" data-testid="sample-run-list">
            {SAMPLE_RUNS.map((r) => (
              <li key={r.id}>
                <button
                  type="button"
                  aria-pressed={r.id === selected.id}
                  onClick={() => setSelectedId(r.id)}
                  className={`flex w-full flex-wrap items-center gap-2 rounded border px-2 py-1.5 text-left text-xs ${
                    r.id === selected.id
                      ? 'border-[var(--color-accent)] bg-[var(--color-accent-tint)]'
                      : 'border-[var(--color-border)] hover:bg-[var(--color-bg-sunken)]'
                  } text-[var(--color-text)] ${FOCUS_RING}`}
                >
                  <SampleTag />
                  <span className="font-mono">{r.id}</span>
                  <span className="text-[var(--color-text-muted)]">{r.status} · {seconds(r.durationMs)}</span>
                </button>
              </li>
            ))}
          </ul>
        </section>

        <RunDetail run={selected} headingId={ids.detail} />
      </div>

      <p className="border-t border-[var(--color-border)] px-3 py-2 text-xs leading-relaxed text-[var(--color-text-muted)] sm:px-4">
        Your own runs show the same kind of information in the Runs tab, and the Diff tab compares two of them. To get there,
        leave sample mode and capture a real run with the guide.
      </p>
    </div>
  );
}

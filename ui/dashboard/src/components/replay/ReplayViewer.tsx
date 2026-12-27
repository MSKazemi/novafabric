import { useState, useRef } from 'react';
import { clsx } from 'clsx';
import { diffReport as fixtureDiffReport, capsules, type DiffReport } from '../../lib/fixtures';
import { approximateNotice, approximateStreamsOf, notCapturedNotices, notComparedNotice, requestSettingNotices } from '../diff/alignedComparison';
import { diffWords, type WordSegment } from '../../lib/wordDiff';
import { shortId } from '../../lib/shortId';
import EmptyState from '../ui/EmptyState';

// ---- word-level diff helpers (D-1) ----

type DiffToken = WordSegment;

function wordDiff(before: string, after: string): DiffToken[] {
  const whole: DiffToken[] = [{ text: before, type: 'removed' }, { text: after, type: 'added' }];
  // Short values only here: a long one is shown whole on each side.
  if (before.length + after.length > 4000) return whole;
  return diffWords(before, after)?.segments ?? whole;
}

function WordDiffView({ tokens, side }: { tokens: DiffToken[]; side: 'before' | 'after' }) {
  return (
    <span className="leading-relaxed break-words">
      {tokens.map((t, i) => {
        if (t.type === 'same') return <span key={i}>{t.text}</span>;
        if (side === 'before' && t.type === 'removed')
          return <mark key={i} className="rounded bg-[color-mix(in_oklab,var(--color-status-failure)_10%,transparent)] text-[var(--color-status-failure)] line-through">{t.text}</mark>;
        if (side === 'after' && t.type === 'added')
          return <mark key={i} className="rounded bg-[color-mix(in_oklab,var(--color-status-success)_5%,transparent)] text-[var(--color-status-success)]">{t.text}</mark>;
        return null;
      })}
    </span>
  );
}

type Mode = 'forensic' | 'mocked' | 'semantic' | 'exact' | 'intervention';

interface ModeMeta {
  value: Mode;
  label: string;
  available: boolean;
  guarantee: string;
  oneLiner: string;
  bannerTone: 'success' | 'pending' | 'failure' | 'muted';
}

// Mirrors src/novafabric/replay/_engine.py and `nova replay --help`. Only `mocked`
// and `intervention` re-run anything; only `mocked` serves tool results, and only
// for MCP `ClientSession.call_tool` (ADR-0300). Model surfaces: ADR-0304.
const MODES: ModeMeta[] = [
  {
    value: 'forensic',
    label: 'Forensic',
    available: true,
    guarantee: 'No re-execution. Read-only inspection of what the capsule recorded.',
    oneLiner: 'The audit mode.',
    bannerTone: 'success',
  },
  {
    value: 'mocked',
    label: 'Mocked',
    available: true,
    guarantee: "Re-run the agent's Python process with the recorded OpenAI / Anthropic replies and MCP tool results served from the capsule.",
    oneLiner: 'No live model call that replay can observe. Tools replay does not intercept still run live — this is not a sandbox.',
    bannerTone: 'pending',
  },
  {
    value: 'semantic',
    label: 'Semantic',
    available: true,
    guarantee: "No re-execution. Scores how similar the capsule's recorded model responses are to each other.",
    oneLiner: 'A consistency check on one run. To compare two runs, use nova diff.',
    bannerTone: 'success',
  },
  {
    value: 'exact',
    label: 'Exact',
    available: true,
    guarantee: 'No re-execution. Checks whether a byte-exact re-run would even be possible.',
    oneLiner: 'For a remote-LLM run the answer is no — and it says why.',
    bannerTone: 'muted',
  },
  {
    value: 'intervention',
    label: 'Intervention',
    available: true,
    guarantee: 'Experimental. Re-runs a counterfactual with one recorded event changed, and writes it as a new capsule.',
    oneLiner: '"What if this reply had been different?"',
    bannerTone: 'pending',
  },
];

export default function ReplayViewer() {
  const [mode, setMode] = useState<Mode>('mocked');
  const meta = MODES.find((m) => m.value === mode)!;

  return (
    <div>
      {/* Mode tab strip */}
      <div role="tablist" aria-label="Replay modes" className="inline-flex items-center gap-1 rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-sunken)] p-1">
        {MODES.map((m) => (
          <button
            key={m.value}
            role="tab"
            aria-selected={mode === m.value}
            onClick={() => m.available && setMode(m.value)}
            disabled={!m.available}
            title={!m.available ? 'Disabled for remote LLM runs' : m.guarantee}
            className={clsx(
              'px-4 py-2 text-sm rounded-md transition-colors',
              mode === m.value
                ? 'bg-[var(--color-bg-raised)] text-[var(--color-text)]'
                : m.available
                ? 'text-[var(--color-text-muted)] hover:text-[var(--color-text)] hover:bg-[var(--color-bg-raised)]'
                : 'text-[var(--color-text-faint)] cursor-not-allowed line-through',
            )}
          >
            {m.label}
          </button>
        ))}
      </div>

      {/* Mode banner */}
      <div className={clsx(
        'mt-4 rounded-lg border p-4',
        meta.bannerTone === 'success' && 'border-[color-mix(in_oklab,var(--color-status-success)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-success)_8%,transparent)]',
        meta.bannerTone === 'pending' && 'border-[color-mix(in_oklab,var(--color-status-pending)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-pending)_8%,transparent)]',
        meta.bannerTone === 'muted' && 'border-[var(--color-border)] bg-[var(--color-bg-sunken)]',
      )}>
        <p className={clsx(
          'text-sm font-medium',
          meta.bannerTone === 'success' && 'text-[var(--color-status-success)]',
          meta.bannerTone === 'pending' && 'text-[var(--color-status-pending)]',
          meta.bannerTone === 'muted' && 'text-[var(--color-text-muted)]',
        )}>
          {meta.guarantee}
        </p>
        <p className="mt-1 text-sm text-[var(--color-text-muted)]">{meta.oneLiner}</p>
      </div>

      {/* Per-mode pane */}
      {mode === 'forensic' && <ForensicPane />}
      {mode === 'mocked' && <MockedPane />}
      {mode === 'semantic' && <SemanticPane />}
      {mode === 'exact' && <ExactPane />}
      {mode === 'intervention' && <InterventionPane />}

      {/* Structural diff (always visible below) */}
      <div className="mt-12">
        <DiffSection />
      </div>
    </div>
  );
}

function ForensicPane() {
  return (
    <div className="mt-6 grid md:grid-cols-2 gap-4 text-sm">
      <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4">
        <h3 className="text-[var(--color-text)] font-medium mb-2">RUN_A — captured outputs</h3>
        <pre className="whitespace-pre-wrap text-xs font-mono text-[var(--color-text-muted)] leading-relaxed">{`Found two issues. Line 42:
  off-by-one in the slice.
Line 78: missing null-check
  on the optional param.
Style: prefer \`is None\`
  over \`== None\`.`}</pre>
      </div>
      <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4">
        <h3 className="text-[var(--color-text)] font-medium mb-2">Forensic summary</h3>
        <ul className="text-xs space-y-1.5 text-[var(--color-text-muted)] font-mono">
          <li>capsule_status: <span className="text-[var(--color-status-success)]">success</span></li>
          <li>exit_code: 0</li>
          <li>duration_ms: 4127</li>
          <li>model_calls: 2 recorded</li>
          <li>tool_calls: 2 recorded</li>
          <li>secret_findings: 0</li>
          <li>schema_drift: <span className="text-[var(--color-status-success)]">none</span></li>
        </ul>
      </div>
    </div>
  );
}

function MockedPane() {
  return (
    <div className="mt-6 rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-5">
      <div className="flex items-center justify-between mb-4">
        <h3 className="text-[var(--color-text)] font-medium">Mocked replay — RUN_A</h3>
        <code className="text-xs text-[var(--color-text-faint)]">replay_id: 01KT2P4Y8WGTHE9MRP4ZRX7QP3</code>
      </div>
      <ul className="space-y-2 text-sm text-[var(--color-text-muted)]">
        <li className="flex items-center gap-2">
          <span className="text-[var(--color-status-success)]">✓</span>
          <span><code className="text-[var(--color-text)]">openai.chat.completions</code> · served from the capsule (1240ms recorded → 0ms replay)</span>
        </li>
        <li className="flex items-center gap-2">
          <span className="text-[var(--color-status-success)]">✓</span>
          <span><code className="text-[var(--color-text)]">openai.chat.completions</code> · served from the capsule (980ms recorded → 0ms replay)</span>
        </li>
        <li className="flex items-center gap-2">
          <span className="text-[var(--color-status-success)]">✓</span>
          <span><code className="text-[var(--color-text)]">mcp.read-file</code> · served from the capsule (MCP call_tool)</span>
        </li>
        <li className="flex items-center gap-2">
          <span className="text-[var(--color-status-success)]">✓</span>
          <span><code className="text-[var(--color-text)]">mcp.run-tests</code> · served from the capsule (MCP call_tool)</span>
        </li>
      </ul>
      <div className="mt-4 pt-4 border-t border-[var(--color-border)] grid grid-cols-3 gap-2 text-xs text-[var(--color-text-muted)]">
        <div><span className="text-[var(--color-text)] font-mono text-base block">2/2</span>model calls served</div>
        <div><span className="text-[var(--color-text)] font-mono text-base block">2/2</span>MCP tool calls served</div>
        <div><span className="text-[var(--color-text)] font-mono text-base block">0</span>env warnings</div>
      </div>
      <p className="mt-3 text-xs text-[var(--color-text-faint)]">
        OpenAI and Anthropic model calls (sync or async, streamed or not) and MCP
        call_tool results are served from the capsule. Tools replay does not intercept — HTTP, shell, files —
        run live; the replay counts only the IPv4/IPv6 connect() calls they make through the Python socket module, so a zero count does not show that nothing reached the network.
      </p>
    </div>
  );
}

function SemanticPane() {
  return (
    <div className="mt-6 rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-5">
      <h3 className="text-[var(--color-text)] font-medium mb-3">Semantic consistency — RUN_A</h3>
      <ul className="text-xs space-y-1.5 text-[var(--color-text-muted)] font-mono">
        <li>recorded model responses: 2</li>
        <li>semantic_similarity: <span className="text-[var(--color-text)]">0.82</span> (mean pairwise text similarity, 0.0–1.0)</li>
        <li>live model calls: 0</li>
      </ul>
      <p className="mt-4 pt-3 border-t border-[var(--color-border)] text-sm text-[var(--color-text-muted)]">
        Nothing is re-run and no judge model is called: the score compares the run's own
        recorded responses with each other. To see what changed between two runs, diff them
        (below).
      </p>
    </div>
  );
}

function ExactPane() {
  return (
    <div className="mt-6 rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-sunken)] p-5">
      <h3 className="text-[var(--color-text)] font-medium mb-2">Exact eligibility — RUN_A</h3>
      <ul className="text-xs space-y-1.5 text-[var(--color-text-muted)] font-mono">
        <li>exact_eligible: <span className="text-[var(--color-status-failure)]">false</span></li>
        <li>· env.lock mode is 'best-effort' — exact replay requires mode=deterministic</li>
        <li>· model_call 01KT2P4Y8W has no seed — exact reproduction of remote LLM responses is not guaranteed</li>
      </ul>
      <p className="mt-3 text-sm text-[var(--color-text-muted)] leading-relaxed">
        Exact mode never replays anything. It checks the conditions a byte-identical re-run
        would need — a deterministic environment lock, a seed on every model call, no tool-schema
        drift — and names each one that fails. Remote LLM APIs do not guarantee determinism, so
        for them the honest answer is no.
      </p>
      <p className="mt-3 text-xs text-[var(--color-text-faint)]">
        Many tools quietly call this "replay" anyway. We don't.
      </p>
    </div>
  );
}

function InterventionPane() {
  return (
    <div className="mt-6 rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-5">
      <h3 className="text-[var(--color-text)] font-medium mb-2">Intervention (experimental) — RUN_A</h3>
      <p className="text-sm text-[var(--color-text-muted)] leading-relaxed">
        Change one recorded event — for example the reply to the first model call — and re-run
        under mocked semantics. The counterfactual is written as a new capsule, so you can
        <code className="text-[var(--color-text)] mx-1">nova diff</code>it against the original.
        Experimental (ADR-0086); tool calls still run live.
      </p>
    </div>
  );
}

/** A pair list longer than this names its differing pairs only, this many at a time (#270). */
const DIFF_LIST_CHUNK = 200;

/**
 * One stream's pairs, bounded so a long run does not mount one element tree per
 * call. A short list is shown in full. A long one lists the differing pairs in
 * order, a chunk at a time, and says how many unchanged pairs it leaves out.
 */
function BoundedPairList<T>({ pairs, differs, className, renderPair }: {
  pairs: T[];
  differs: (pair: T) => boolean;
  className: string;
  renderPair: (pair: T, i: number) => React.ReactNode;
}) {
  const [limit, setLimit] = useState(DIFF_LIST_CHUNK);
  const list = useRef<HTMLUListElement>(null);
  const listed = pairs.length > DIFF_LIST_CHUNK ? pairs.filter(differs) : pairs;
  const shown = listed.slice(0, limit);
  const omitted = pairs.length - listed.length;
  const left = listed.length - shown.length;
  return (
    <>
      {omitted > 0 && (
        <p className="text-xs text-[var(--color-text-muted)] mb-2">
          {omitted === 1
            ? '1 unchanged pair is not listed here; the counts above include it.'
            : `${omitted} unchanged pairs are not listed here; the counts above include them.`}
        </p>
      )}
      <ul ref={list} tabIndex={-1} className={className}>{shown.map(renderPair)}</ul>
      {left > 0 && (
        <button
          type="button"
          onClick={() => {
            // The last chunk takes the button with it; focus stays on the list.
            if (left <= DIFF_LIST_CHUNK) list.current?.focus({ preventScroll: true });
            setLimit(n => n + DIFF_LIST_CHUNK);
          }}
          className="mt-2 rounded border border-[var(--color-border-strong)] px-2.5 py-1 text-xs font-medium text-[var(--color-text)] hover:bg-[var(--color-bg-sunken)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-accent)]"
        >
          {`Show ${Math.min(DIFF_LIST_CHUNK, left)} more (${shown.length} of ${listed.length} differing pairs shown)`}
        </button>
      )}
    </>
  );
}

/** Says that a list holds only the first pairs of a long comparison. */
function PairsLoaded({ loaded, total, calls }: { loaded: number; total?: number; calls: string }) {
  if (total === undefined || loaded >= total) return null;
  return (
    <p className="text-xs text-[var(--color-status-pending)] mb-2">
      {`First ${loaded.toLocaleString('en-US')} of ${total.toLocaleString('en-US')} ${calls} loaded: a difference in the others is counted above but not listed.`}
    </p>
  );
}

export function DiffSection({ report }: { report?: DiffReport } = {}) {
  const d = report ?? fixtureDiffReport;
  const approximate = approximateNotice(approximateStreamsOf(d.approximate_alignment));
  const uncompared = notComparedNotice([
    ...d.sections.model_calls.pairs.flatMap(p => (p.not_compared ? [p.not_compared] : [])),
    ...d.sections.tool_calls.pairs.flatMap(p => (p.content_not_comparable ? [p.content_not_comparable] : [])),
  ], d.not_compared_total);
  const notCaptured = notCapturedNotices(d.records_not_captured, d.run_a_id, d.run_b_id);
  const requestSettings = requestSettingNotices(d.request_settings_not_compared, d.request_settings_other_key);
  return (
    <div>
      <header className="flex flex-wrap items-center justify-between gap-2 mb-4">
        <div>
          <h2 className="text-2xl font-medium tracking-tight text-[var(--color-text)]">Structural diff</h2>
          <p className="mt-1 text-sm text-[var(--color-text-muted)]">
            <code className="text-[var(--color-text)] font-mono text-xs">{shortId(d.run_a_id, 10)}</code> vs
            <code className="text-[var(--color-text)] font-mono text-xs ml-1">{shortId(d.run_b_id, 10)}</code>
          </p>
        </div>
        <div className="flex flex-wrap gap-3 text-xs">
          <DiffSummaryStat label="changed" count={d.summary.changed} tone="failure" />
          <DiffSummaryStat label="added" count={d.summary.added} tone="success" />
          <DiffSummaryStat label="removed" count={d.summary.removed} tone="muted" />
        </div>
      </header>

      {approximate && (
        <p className="mb-3 text-xs text-[var(--color-status-pending)]" data-testid="approximate-alignment">
          {approximate}
        </p>
      )}
      {notCaptured.map(line => (
        <p key={line} className="mb-3 text-xs text-[var(--color-status-pending)]" data-testid="records-not-captured">{line}</p>
      ))}
      {uncompared && <p className="mb-3 text-xs text-[var(--color-status-pending)]">{uncompared}</p>}
      {requestSettings.map(line => (
        <p key={line} className="mb-3 text-xs text-[var(--color-status-pending)]" data-testid="request-settings-note">{line}</p>
      ))}

      <div className="space-y-3">
        <DiffPanel title="Environment" change_count={d.sections.environment.changes.length}>
          {d.sections.environment.changes.length === 0 ? (
            <EmptyState variant="line" message="No environment changes." />
          ) : (
            <ul className="space-y-2">
              {d.sections.environment.changes.map((c, i) => (
                <li key={i} className="text-xs">
                  <div className="flex items-center gap-2 mb-1">
                    <code className="text-[var(--color-text-muted)]">{c.field}</code>
                    <span className={clsx(
                      'px-1.5 py-0.5 rounded text-[10px] font-medium uppercase tracking-wider',
                      c.severity === 'major' && 'bg-[color-mix(in_oklab,var(--color-status-failure)_15%,transparent)] text-[var(--color-status-failure)]',
                      c.severity === 'minor' && 'bg-[color-mix(in_oklab,var(--color-status-pending)_15%,transparent)] text-[var(--color-status-pending)]',
                    )}>{c.severity}</span>
                  </div>
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-2 font-mono">
                    <div className="rounded border border-[color-mix(in_oklab,var(--color-status-failure)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-failure)_5%,transparent)] p-2 text-[var(--color-text-muted)] text-xs leading-relaxed break-all">
                      <span className="text-[var(--color-status-failure)] mr-1">−</span>
                      {String(c.before ?? '')}
                    </div>
                    <div className="rounded border border-[color-mix(in_oklab,var(--color-status-success)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-success)_5%,transparent)] p-2 text-[var(--color-text-muted)] text-xs leading-relaxed break-all">
                      <span className="text-[var(--color-status-success)] mr-1">+</span>
                      {String(c.after ?? '')}
                    </div>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </DiffPanel>

        <DiffPanel title="Model calls" change_count={d.sections.model_calls.changed} defaultOpen>
          <p className="text-xs text-[var(--color-text-muted)] mb-3">
            {d.sections.model_calls.aligned} aligned / {d.sections.model_calls.changed} changed / {d.sections.model_calls.added} added / {d.sections.model_calls.removed} removed
          </p>
          <PairsLoaded loaded={d.sections.model_calls.pairs.length} total={d.sections.model_calls.pairs_total} calls="model calls" />
          <BoundedPairList
            key={`${d.run_a_id}:${d.run_b_id}`}
            pairs={d.sections.model_calls.pairs}
            differs={pair => pair.changes.length > 0 || Boolean(pair.not_compared)}
            className="space-y-3"
            renderPair={(pair) => (
              <li key={pair.index} className="rounded border border-[var(--color-border)] p-3 bg-[var(--color-bg-raised)]">
                <header className="flex items-center justify-between text-xs mb-2">
                  <code className="text-[var(--color-text)] font-mono">model_call[{pair.index}]</code>
                  <code className="text-[var(--color-text-faint)]">{pair.a_call_id} → {pair.b_call_id}</code>
                </header>
                {pair.not_compared && (
                  <p className="text-xs text-[var(--color-status-pending)] mb-2">content not compared: {pair.not_compared}</p>
                )}
                {pair.changes.length === 0 ? (
                  pair.not_compared ? null : <p className="text-xs text-[var(--color-status-success)]">no changes</p>
                ) : (
                  <ul className="space-y-2">
                    {pair.changes.map((c, i) => {
                      const isTextEligible = typeof c.before === 'string' && typeof c.after === 'string' && c.before.length + c.after.length > 20;
                      const tokens = isTextEligible ? wordDiff(c.before, c.after) : null;
                      return (
                        <li key={i} className="text-xs">
                          <div className="flex items-center gap-2 mb-1">
                            <code className="text-[var(--color-text-muted)]">{c.field}</code>
                            <span className={clsx(
                              'px-1.5 py-0.5 rounded text-[10px] font-medium uppercase tracking-wider',
                              c.severity === 'major' && 'bg-[color-mix(in_oklab,var(--color-status-failure)_15%,transparent)] text-[var(--color-status-failure)]',
                              c.severity === 'minor' && 'bg-[color-mix(in_oklab,var(--color-status-pending)_15%,transparent)] text-[var(--color-status-pending)]',
                            )}>{c.severity}</span>
                          </div>
                          <div className="grid grid-cols-1 md:grid-cols-2 gap-2 mt-2 font-mono">
                            <div className="rounded border border-[color-mix(in_oklab,var(--color-status-failure)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-failure)_5%,transparent)] p-2 text-[var(--color-text-muted)] text-xs leading-relaxed">
                              <span className="text-[var(--color-status-failure)] mr-1">−</span>
                              {tokens ? <WordDiffView tokens={tokens} side="before" /> : c.before}
                            </div>
                            <div className="rounded border border-[color-mix(in_oklab,var(--color-status-success)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-success)_5%,transparent)] p-2 text-[var(--color-text-muted)] text-xs leading-relaxed">
                              <span className="text-[var(--color-status-success)] mr-1">+</span>
                              {tokens ? <WordDiffView tokens={tokens} side="after" /> : c.after}
                            </div>
                          </div>
                        </li>
                      );
                    })}
                  </ul>
                )}
              </li>
            )}
          />
        </DiffPanel>

        <DiffPanel title="Tool calls" change_count={(d.sections.tool_calls.changed ?? 0) + (d.sections.tool_calls.added ?? 0) + (d.sections.tool_calls.removed ?? 0)}>
          {d.sections.tool_calls.pairs.length === 0 ? (
            <EmptyState variant="line" message="No tool calls recorded." />
          ) : (
            <>
              <p className="text-xs text-[var(--color-text-muted)] mb-3">
                {d.sections.tool_calls.aligned} aligned / {d.sections.tool_calls.changed ?? 0} changed / {d.sections.tool_calls.added ?? 0} added / {d.sections.tool_calls.removed ?? 0} removed
              </p>
              <PairsLoaded loaded={d.sections.tool_calls.pairs.length} total={d.sections.tool_calls.pairs_total} calls="tool calls" />
              <BoundedPairList
                key={`${d.run_a_id}:${d.run_b_id}`}
                pairs={d.sections.tool_calls.pairs}
                differs={p => Boolean(p.changed || p.added || p.removed || p.result_changed || p.content_not_comparable)}
                className="space-y-1.5"
                renderPair={(p, i) => {
                  // `changed` also covers a change of arguments or status alone.
                  const changed = p.changed || p.result_changed;
                  const unknown = Boolean(p.content_not_comparable);
                  const tone = p.added ? 'success' : p.removed ? 'failure' : changed || unknown ? 'pending' : 'muted';
                  const toneClasses: Record<string, string> = {
                    success: 'border-[color-mix(in_oklab,var(--color-status-success)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-success)_5%,transparent)]',
                    failure: 'border-[color-mix(in_oklab,var(--color-status-failure)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-failure)_5%,transparent)]',
                    pending: 'border-[color-mix(in_oklab,var(--color-status-pending)_30%,transparent)] bg-[color-mix(in_oklab,var(--color-status-pending)_5%,transparent)]',
                    muted: 'border-[var(--color-border)] bg-transparent',
                  };
                  const found = p.added ? '+ added' : p.removed ? '− removed' : p.result_changed ? '~ result changed' : changed ? '~ changed' : null;
                  const badge = !unknown ? found ?? '= unchanged' : found ? `${found} · content not compared` : '? content not compared';
                  const badgeClasses: Record<string, string> = {
                    success: 'text-[var(--color-status-success)]',
                    failure: 'text-[var(--color-status-failure)]',
                    pending: 'text-[var(--color-status-pending)]',
                    muted: 'text-[var(--color-text-faint)]',
                  };
                  return (
                    <li key={i} className={clsx('rounded border px-3 py-2 flex items-center gap-3 text-xs font-mono', toneClasses[tone])}>
                      <code className="text-[var(--color-text)] flex-1 truncate">{p.tool_name ?? '(unknown)'}</code>
                      <span className={clsx('shrink-0 text-[10px]', badgeClasses[tone])}>{badge}</span>
                      {p.mutation_class && (
                        <span className={clsx(
                          'px-1.5 py-0.5 rounded text-[10px] font-medium uppercase tracking-wider shrink-0',
                          p.mutation_class === 'read' && 'bg-[var(--color-bg-sunken)] text-[var(--color-text-faint)]',
                          p.mutation_class === 'write' && 'bg-[color-mix(in_oklab,var(--color-status-pending)_15%,transparent)] text-[var(--color-status-pending)]',
                          p.mutation_class === 'delete' && 'bg-[color-mix(in_oklab,var(--color-status-failure)_15%,transparent)] text-[var(--color-status-failure)]',
                          p.mutation_class === 'external_side_effect' && 'bg-[color-mix(in_oklab,var(--color-status-pending)_15%,transparent)] text-[var(--color-status-pending)]',
                          !['read','write','delete','external_side_effect'].includes(p.mutation_class) && 'bg-[var(--color-bg-sunken)] text-[var(--color-text-faint)]',
                        )}>
                          {p.mutation_class === 'external_side_effect' ? 'ext. effect' : p.mutation_class}
                        </span>
                      )}
                      {p.tool_call_id_a && <code className="text-[var(--color-text-faint)] text-[10px] shrink-0 hidden sm:block">{p.tool_call_id_a.slice(0, 10)}</code>}
                    </li>
                  );
                }}
              />
            </>
          )}
        </DiffPanel>

        <DiffPanel title="Outputs" change_count={d.sections.outputs.changes.length} defaultOpen>
          <ul className="space-y-2">
            {d.sections.outputs.changes.map((c, i) => (
              <li key={i} className="text-xs">
                <code className="text-[var(--color-text)] font-mono">{c.path}</code>
                <div className="mt-1 grid grid-cols-2 gap-2 font-mono text-[10px] text-[var(--color-text-faint)]">
                  <span>before: {c.before_hash?.slice(0, 16)}…</span>
                  <span>after:  {c.after_hash?.slice(0, 16)}…</span>
                </div>
              </li>
            ))}
          </ul>
        </DiffPanel>
      </div>
    </div>
  );
}

function DiffSummaryStat({ label, count, tone }: { label: string; count: number; tone: 'success' | 'failure' | 'muted' }) {
  const toneClass =
    tone === 'success' ? 'text-[var(--color-status-success)]'
    : tone === 'failure' ? 'text-[var(--color-status-failure)]'
    : 'text-[var(--color-text-muted)]';
  return (
    <div className="flex items-center gap-1.5">
      <span className={clsx('font-mono text-base', toneClass)}>{count}</span>
      <span className="text-[var(--color-text-faint)] uppercase tracking-wider text-[10px]">{label}</span>
    </div>
  );
}

function DiffPanel({ title, change_count, defaultOpen, children }: { title: string; change_count: number; defaultOpen?: boolean; children: React.ReactNode }) {
  return (
    <details open={defaultOpen} className="group rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)]">
      <summary className="flex items-center justify-between cursor-pointer list-none px-4 py-3 hover:bg-[var(--color-bg-sunken)] rounded-lg transition-colors">
        <div className="flex items-center gap-3">
          <span className="text-sm font-medium text-[var(--color-text)]">{title}</span>
          <span className={clsx(
            'px-1.5 py-0.5 rounded text-[10px] font-medium',
            change_count === 0
              ? 'bg-[var(--color-bg-sunken)] text-[var(--color-text-muted)]'
              : 'bg-[color-mix(in_oklab,var(--color-status-failure)_15%,transparent)] text-[var(--color-status-failure)]',
          )}>
            {change_count} {change_count === 1 ? 'change' : 'changes'}
          </span>
        </div>
        <svg width="14" height="14" viewBox="0 0 14 14" fill="none" className="text-[var(--color-text-faint)] transition-transform group-open:rotate-90" aria-hidden="true">
          <path d="M5 3L9 7L5 11" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </summary>
      <div className="px-4 pb-4 pt-1 border-t border-[var(--color-border)]">
        {children}
      </div>
    </details>
  );
}

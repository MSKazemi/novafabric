import { useState } from 'react';
import { clsx } from 'clsx';
import { diffReport } from '../../lib/fixtures';
import { DiffSection } from './DiffSection';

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
        <DiffSection report={diffReport} />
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

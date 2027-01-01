import { useAskedFor } from '../../../lib/useAskedFor';
import { useState, useEffect, useCallback } from 'react';
import { clsx } from 'clsx';
import { api, type CaptureLevelInfo, type PolicyInput, type PolicyDecision } from '../../../lib/api';
import { SuggestInput } from '../../ui/SuggestInput';
import SuggestionsNotice from '../../ui/SuggestionsNotice';
import { useRunIdSuggestions, useSuggestions } from '../../../lib/useSuggestions';
import CopyButton from '../../ui/CopyButton';
import { FIELD_EDGE } from '../../../lib/fieldClass';
import ActionGateNote, { useActionAvailability } from '../../ui/ActionGateNote';
import { FEATURE_CAPABILITY, mayRead } from '../../../lib/featureGate';
import { ErrorBox } from '../helpers';
import LoadError from '../../ui/LoadError';
import EmptyState from '../../ui/EmptyState';
import PartNotice from '../../ui/PartNotice';
import { readFailureText } from '../../../lib/capabilityState';
import OperationStatus, { BusyDots } from '@/components/ui/OperationStatus';
import ConfirmDialog from '../ConfirmDialog';
import CliEquivalent, { NoCliCommand } from '@/components/ui/CliEquivalent';
import { novaCommand, orPlaceholder, pathWord } from '../../../lib/shell';

// DB-CAP-1 — Capture-level policy panel (v0.18.0, cap-004)
function CaptureLevelPanel() {
  const [data, setData] = useState<CaptureLevelInfo | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [loadErr, setLoadErr] = useState<string | null>(null);
  const [selected, setSelected] = useState<string>('');
  const [submitting, setSubmitting] = useState(false);
  // `level` is the level the instruction was made for: it is shown only while that
  // level is still the one selected, so its command is never shown (or copied) under
  // another level's name.
  const [result, setResult] = useState<{ level: string; instruction: string; note: string } | null>(null);

  useEffect(() => {
    api.captureLevelGet()
      .then((r) => { setData(r); setSelected(r.current_level); })
      .catch((e) => setLoadErr(readFailureText(e)));
  }, []);

  const gate = useActionAvailability(FEATURE_CAPABILITY.captureLevelSet);

  const submit = useCallback(async () => {
    if (!selected || selected === data?.current_level) return;
    setSubmitting(true);
    setErr(null);
    setResult(null);
    try {
      const r = await api.captureLevelSet(selected);
      setResult({ level: selected, instruction: r.instruction, note: r.note });
    } catch (e) {
      setErr(readFailureText(e));
    } finally {
      setSubmitting(false);
    }
  }, [selected, data]);

  // How much is captured is a choice, not a result: no green, no accent.
  const levelColor: Record<string, string> = {
    minimal:    'text-[var(--color-text)]',
    standard:   'text-[var(--color-text)]',
    forensic:   'text-[var(--color-status-pending)]',
    air_gapped: 'text-[var(--color-status-failure)]',
  };

  return (
    <section className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3">
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-xs font-semibold text-[var(--color-text)]">Capture Level Policy</h2>
          <p className="text-[10px] text-[var(--color-text-faint)] mt-0.5">
            cap-004 · only forensic / air_gapped change capture today
          </p>
        </div>
        <span className="text-[9px] font-mono uppercase tracking-wider px-1.5 py-0.5 rounded border border-[var(--color-border)] text-[var(--color-text-faint)]">
          ADR-0066
        </span>
      </div>

      <OperationStatus
        busy={submitting}
        name="Capture level"
        done={result ? `Capture level ${result.level}: not set yet. A restart is required, and the command is shown.` : null}
      />
      {loadErr && <LoadError what="the capture level" error={loadErr} />}
      {err && <ErrorBox message={err} />}

      {data && (
        <>
          <div className="grid grid-cols-2 gap-3 items-end">
            <div className="space-y-1">
              <p className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">Current level</p>
              <span className={clsx('text-sm font-mono font-bold', levelColor[data.current_level])}>{data.current_level}</span>
            </div>
            <div className="space-y-1">
              <label className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">Change to</label>
              <select
                aria-label="Change capture level to"
                value={selected}
                onChange={(e) => setSelected(e.target.value)}
                className={`${FIELD_EDGE} text-xs rounded bg-[var(--color-bg-sunken)] px-2 py-1.5 font-mono w-full`}
              >
                {Object.keys(data.tiers).map((lvl) => (
                  <option key={lvl} value={lvl}>{lvl}</option>
                ))}
              </select>
            </div>
          </div>

          <div className="space-y-1">
            <p className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">
              Designed field allowlist for <span className={levelColor[selected]}>{selected}</span>
              {data.allowlist_enforced === false && <span> (not enforced)</span>}
            </p>
            {data.enforcement?.[selected] && (
              <p className="text-[10px] text-[var(--color-text-muted)]">
                <span className="font-mono">{data.enforcement[selected].enforced ? 'changes capture' : 'no effect today'}</span>
                {' · '}{data.enforcement[selected].effect}
              </p>
            )}
            <pre className="text-[10px] font-mono bg-[var(--color-bg-sunken)] rounded border border-[var(--color-border)] p-2.5 whitespace-pre-wrap text-[var(--color-text-muted)] max-h-24 overflow-auto">
              {(data.tiers[selected] ?? []).join(', ')}
            </pre>
          </div>

          <button
            onClick={submit}
            disabled={submitting || selected === data.current_level || !gate.enabled}
            className={clsx(
              'text-xs font-mono px-4 py-1.5 rounded border transition-colors',
              submitting || selected === data.current_level || !gate.enabled
                ? 'border-[var(--color-border)] text-[var(--color-text-faint)] cursor-not-allowed'
                : 'border-[var(--color-accent)] text-[var(--color-accent)] hover:bg-[var(--color-accent)] hover:text-[var(--color-accent-fg)]',
            )}
          >
            {submitting ? 'validating…' : 'Set'}
          </button>
          <CliEquivalent command={novaCommand('nova policy capture-level set', { options: [['--level', selected]] })} />
          <ActionGateNote availability={gate} />

          {result && result.level === selected && (
            <div className="rounded border border-[color-mix(in_oklab,var(--color-status-pending)_35%,transparent)] bg-[color-mix(in_oklab,var(--color-status-pending)_8%,transparent)] px-3 py-2 space-y-2">
              <p className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">Restart required for {result.level}</p>
              <div className="relative">
                <pre className="text-[11px] font-mono text-[var(--color-text)] whitespace-pre-wrap break-all pr-24">{result.instruction}</pre>
                <div className="absolute top-0 right-0">
                  <CopyButton text={result.instruction} label="cmd" />
                </div>
              </div>
              <p className="text-[10px] text-[var(--color-text-muted)]">{result.note}</p>
            </div>
          )}
        </>
      )}

      <p className="text-[10px] text-[var(--color-text-faint)]">{data?.note ?? ''}</p>
    </section>
  );
}

function lintRego(src: string): string | null {
  const s = src.trim();
  if (!s) return null;
  if (!s.includes('package ')) return 'Missing package declaration';
  const opens = (s.match(/\{/g) ?? []).length;
  const closes = (s.match(/\}/g) ?? []).length;
  if (opens !== closes) return `Unbalanced braces (${opens} opening, ${closes} closing)`;
  return null;
}

/** Reasons the engine gives when it denies because it evaluated nothing (it fails closed). */
const NOT_EVALUATED_REASONS = [
  'no policy registered for action',
  'invalid Rego package name',
  'opa sandbox unavailable',
  'opa eval timed out',
  'opa eval error',
  'opa response parse error',
];

function notEvaluated(decision: PolicyDecision): boolean {
  return !decision.allow && NOT_EVALUATED_REASONS.some((r) => decision.reason.startsWith(r));
}

const ACTIONS = ['promote', 'replay_mutating', 'evidence_export', 'dataset_license'] as const;
const RESOURCE_KINDS = ['asset', 'capsule', 'replay'] as const;

export default function PolicyTab() {
  // Form state
  const [action, setAction] = useState<string>(ACTIONS[0]);
  const [user, setUser] = useState('');
  const [roles, setRoles] = useState('');
  const [resourceKind, setResourceKind] = useState<string>(RESOURCE_KINDS[0]);
  const [resourceRef, setResourceRef] = useState('');
  const [evalScore, setEvalScore] = useState('');
  const [unsafeSkips, setUnsafeSkips] = useState('');

  // Suggestion pools loaded from the server
  const assetRefs = useSuggestions(async () => {
    if (!(await mayRead('registry'))) return [];
    return (await api.listAssets({ limit: 500 })).assets.map(a => `${a.name}@${a.version}`);
  });
  const runs = useRunIdSuggestions(500);

  // Rego source linting
  const [policySource, setPolicySource] = useState('');
  const [lintError, setLintError] = useState<string | null>(null);

  useEffect(() => {
    const id = setTimeout(() => setLintError(lintRego(policySource)), 300);
    return () => clearTimeout(id);
  }, [policySource]);

  // Result state
  const [submitting, setSubmitting] = useState(false);
  const asked = useAskedFor([
    action, user, roles, resourceKind, resourceRef, evalScore, unsafeSkips, policySource,
  ]);
  const [answer, setDecision] = useState<PolicyDecision | null>(null);
  const decision = asked.matches ? answer : null;
  const [opaNotFound, setOpaNotFound] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [explainMode, setExplainMode] = useState(false);
  const [showTrace, setShowTrace] = useState(false);

  const checkGate = useActionAvailability(FEATURE_CAPABILITY.policyCheck);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setSubmitting(true);
    setDecision(null);
    asked.remember();
    setOpaNotFound(false);
    setError(null);
    setShowTrace(false);

    const input: PolicyInput = {
      action,
      subject: {
        user: user.trim() || 'anonymous',
        roles: roles.split(',').map(r => r.trim()).filter(Boolean),
      },
      resource: {
        kind: resourceKind,
        ref: resourceRef.trim() || 'unknown',
        ...(action === 'promote' && evalScore.trim()
          ? { eval_score: parseFloat(evalScore) }
          : {}),
        ...(action === 'promote' && unsafeSkips.trim()
          ? { unsafe_skips: parseInt(unsafeSkips, 10) }
          : {}),
      },
    };

    try {
      const result = await api.checkPolicy(input, explainMode, policySource.trim() || undefined);
      // Detect OPA-not-found by the reason string (the backend returns allow=false with this specific message)
      if (!result.allow && result.reason.includes('opa binary not found')) {
        setOpaNotFound(true);
      }
      setDecision(result);
    } catch (e) {
      setError(readFailureText(e));
    } finally {
      setSubmitting(false);
    }
  };

  const inputClass =
    `${FIELD_EDGE} w-full text-xs rounded bg-[var(--color-bg-sunken)] px-2 py-1.5 font-mono focus:outline-none`;
  const labelClass =
    'text-[10px] text-[var(--color-text-faint)] font-mono uppercase tracking-wider';

  return (
    <div className="space-y-4">
      <CaptureLevelPanel />
      <OperationStatus
        busy={submitting}
        name="Policy check"
        done={!decision ? null : opaNotFound ? 'Policy check: not run, the opa program was not found.' : notEvaluated(decision) ? 'Policy check: not evaluated, treated as a denial.' : `Policy check: ${decision.allow ? 'ALLOW' : 'DENY'}.`}
      />

      <div className="flex items-center justify-between text-xs">
        <p className="text-[var(--color-text-muted)]">
          Test OPA/Rego policy rules interactively.
        </p>
      </div>

      {/* Form */}
      <form
        onSubmit={handleSubmit}
        className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-4"
      >
        <p className="text-xs font-semibold text-[var(--color-text-muted)] uppercase tracking-wider">
          Policy input
        </p>

        {/* Row 1: Action */}
        <div className="space-y-1">
          <label className={labelClass}>Action</label>
          <select
            aria-label="Action"
            value={action}
            onChange={e => setAction(e.target.value)}
            className={inputClass}
          >
            {ACTIONS.map(a => (
              <option key={a} value={a}>{a}</option>
            ))}
          </select>
        </div>

        {/* Row 2: Subject */}
        <div className="grid grid-cols-2 gap-3">
          <div className="space-y-1">
            <label className={labelClass}>Subject — user</label>
            <input
              aria-label="Subject user"
              type="text"
              value={user}
              onChange={e => setUser(e.target.value)}
              placeholder="alice"
              className={inputClass}
            />
          </div>
          <div className="space-y-1">
            <label className={labelClass}>Subject — roles (comma-separated)</label>
            <input
              aria-label="Subject roles (comma-separated)"
              type="text"
              value={roles}
              onChange={e => setRoles(e.target.value)}
              placeholder="platform-engineer, reviewer"
              className={inputClass}
            />
          </div>
        </div>

        {/* Row 3: Resource */}
        <div className="grid grid-cols-[auto_1fr] gap-3">
          <div className="space-y-1">
            <label className={labelClass}>Resource kind</label>
            <select
              aria-label="Resource kind"
              value={resourceKind}
              onChange={e => setResourceKind(e.target.value)}
              className={inputClass}
            >
              {RESOURCE_KINDS.map(k => (
                <option key={k} value={k}>{k}</option>
              ))}
            </select>
          </div>
          <div className="space-y-1">
            <label className={labelClass}>Resource ref</label>
            <SuggestInput
              aria-label="Resource ref"
              value={resourceRef}
              onChange={setResourceRef}
              suggestions={resourceKind === 'asset' ? assetRefs.values : runs.values}
              placeholder={resourceKind === 'asset' ? 'my-model@v1.2.3' : 'run_id'}
              className={inputClass}
            />
            {resourceKind === 'asset'
              ? <SuggestionsNotice what="asset suggestions" suggestions={assetRefs} />
              : <SuggestionsNotice what="run suggestions" suggestions={runs} />}
          </div>
        </div>

        {/* Conditional: promote-only fields */}
        {action === 'promote' && (
          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1">
              <label className={labelClass}>Eval score (0–1, optional)</label>
              <input
                aria-label="Eval score (0 to 1, optional)"
                type="number"
                min={0}
                max={1}
                step={0.01}
                value={evalScore}
                onChange={e => setEvalScore(e.target.value)}
                placeholder="0.85"
                className={inputClass}
              />
            </div>
            <div className="space-y-1">
              <label className={labelClass}>Unsafe skips (optional)</label>
              <input
                aria-label="Unsafe skips (optional)"
                type="number"
                min={0}
                value={unsafeSkips}
                onChange={e => setUnsafeSkips(e.target.value)}
                placeholder="0"
                className={inputClass}
              />
            </div>
          </div>
        )}

        {/* Rego source */}
        <div className="space-y-1">
          <label className={labelClass}>Rego source (optional — evaluated when provided; uses bundled policy if empty)</label>
          <textarea
            aria-label="Rego source (optional)"
            value={policySource}
            onChange={e => setPolicySource(e.target.value)}
            rows={6}
            placeholder={'package novafabric.authz\n\ndefault allow = false\n\nallow {\n  input.subject.roles[_] == "platform-engineer"\n}'}
            className={`${inputClass} resize-y`}
          />
          {lintError && (
            <p className="text-[11px] text-[var(--color-status-pending)] bg-[color-mix(in_oklab,var(--color-status-pending)_10%,transparent)] rounded px-2 py-1 mt-1">
              ⚠ {lintError} — advisory only, you can still save
            </p>
          )}
        </div>

        {/* Submit */}
        <div className="flex items-center gap-3">
          <button
            type="submit"
            disabled={submitting || !checkGate.enabled}
            className={clsx(
              'text-xs font-mono px-4 py-1.5 rounded border',
              submitting
                ? 'border-[var(--color-border)] text-[var(--color-text-faint)] cursor-wait'
                : 'border-[var(--color-accent)] text-[var(--color-accent)] hover:bg-[var(--color-accent)] hover:text-[var(--color-accent-fg)]',
            )}
          >
            {submitting ? 'checking…' : 'run policy check'}
          </button>
          <label className="flex items-center gap-1.5 cursor-pointer select-none">
            <input
              type="checkbox"
              checked={explainMode}
              onChange={e => setExplainMode(e.target.checked)}
              className="accent-[var(--color-accent)] h-3 w-3"
            />
            <span className="text-[10px] font-mono text-[var(--color-text-faint)] uppercase tracking-wider">explain</span>
          </label>
        </div>
        <NoCliCommand>evaluates one request the way this form does.</NoCliCommand>
        <ActionGateNote availability={checkGate} />
      </form>

      {/* Error */}
      {error && (
        <ErrorBox message={error} />
      )}

      {/* OPA not found warning */}
      {opaNotFound && decision && (
        <div className="rounded border border-[var(--color-status-pending)] bg-[var(--color-pending-tint)] p-4 space-y-1">
          <p className="text-xs font-semibold text-[var(--color-status-pending)] uppercase tracking-wider">OPA not installed</p>
          <p className="text-xs text-[var(--color-text-muted)]">{decision.reason}</p>
          <p className="text-xs text-[var(--color-text-muted)] font-mono mt-1">
            Install: <a
              href="https://www.openpolicyagent.org/docs/latest/#running-opa"
              target="_blank"
              rel="noopener noreferrer"
              className="underline"
            >
              openpolicyagent.org/docs/latest
            </a>
          </p>
        </div>
      )}

      {/* Decision result (only shown when OPA is available) */}
      {decision && !opaNotFound && (
        <div className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] overflow-hidden">
          {/* ALLOW / DENY badge */}
          <div
            className={clsx(
              'px-6 py-5 flex items-center gap-4 border-b border-[var(--color-border)]',
              decision.allow
                ? 'bg-[color-mix(in_oklab,var(--color-status-success)_10%,var(--color-bg-raised))]'
                : notEvaluated(decision)
                  ? 'bg-[var(--color-pending-tint)]'
                  : 'bg-[color-mix(in_oklab,var(--color-status-failure)_10%,var(--color-bg-raised))]',
            )}
          >
            <span
              className={clsx(
                'text-2xl font-bold font-mono tracking-widest px-4 py-2 rounded',
                decision.allow
                  ? 'text-[var(--color-status-success)] border border-[color-mix(in_oklab,var(--color-status-success)_40%,transparent)]'
                  : notEvaluated(decision)
                    ? 'text-[var(--color-status-pending)] border border-[var(--color-status-pending)]'
                    : 'text-[var(--color-status-failure)] border border-[color-mix(in_oklab,var(--color-status-failure)_40%,transparent)]',
              )}
            >
              {notEvaluated(decision) ? 'NOT EVALUATED' : decision.allow ? 'ALLOW' : 'DENY'}
            </span>
            {decision.reason && (
              <p className="text-sm text-[var(--color-text-muted)] flex-1">{decision.reason}</p>
            )}
            {notEvaluated(decision) && (
              <p className="text-xs text-[var(--color-text-muted)]">Treated as a denial.</p>
            )}
          </div>

          {/* Metadata row */}
          <div className="px-4 py-3 flex flex-wrap items-center gap-4 text-[10px] font-mono text-[var(--color-text-faint)]">
            <span>
              <span className="text-[var(--color-text-muted)] mr-1">decision_id</span>
              {decision.decision_id || '—'}
            </span>
            <span>
              <span className="text-[var(--color-text-muted)] mr-1">policy_path</span>
              {decision.policy_path || '—'}
            </span>
            {decision.trace_text && (
              <button
                onClick={() => setShowTrace(v => !v)}
                className="ml-auto text-[var(--color-accent)] hover:underline"
              >
                {showTrace ? 'hide trace' : 'show trace ↓'}
              </button>
            )}
          </div>

          {/* OPA trace panel */}
          {showTrace && decision.trace_text && (
            <div className="border-t border-[var(--color-border)]">
              <div className="px-4 py-2 flex items-center gap-2 bg-[var(--color-bg-sunken)]">
                <span className="text-[10px] font-mono text-[var(--color-text-faint)] uppercase tracking-wider">
                  opa trace — explain full
                </span>
              </div>
              <pre className="px-4 py-3 text-[11px] font-mono text-[var(--color-text-muted)] overflow-x-auto max-h-64 overflow-y-auto whitespace-pre leading-relaxed">
                {decision.trace_text}
              </pre>
            </div>
          )}
        </div>
      )}

      <PolicyTestPanel />
      <PolicyExplainPanel />
      <PolicyInventoryPanel />
      <PolicySignPanel />
    </div>
  );
}

function PolicyTestPanel() {
  const [bundlePath, setBundlePath] = useState('');
  const [loading, setLoading] = useState(false);
  const asked = useAskedFor([bundlePath]);
  const [answer, setResult] = useState<{ ok: boolean; exit_code?: number; output: string; bundle_path?: string; backend?: string; reason?: string } | null>(null);
  const result = asked.matches ? answer : null;
  const [err, setErr] = useState<string | null>(null);

  const gate = useActionAvailability(FEATURE_CAPABILITY.policyTest);

  const run = useCallback(async () => {
    setLoading(true);
    setErr(null);
    setResult(null);
    asked.remember();
    try {
      const r = await api.policyTest(bundlePath.trim() || undefined);
      setResult(r);
    } catch (e) {
      setErr(readFailureText(e));
    } finally {
      setLoading(false);
    }
  }, [bundlePath]);

  // `opa test` exits 0 for a bundle that holds no test, and then prints no PASS line.
  const noTest = !!result?.ok && !/^PASS: /m.test(result.output);

  return (
    <section className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3">
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-xs font-semibold text-[var(--color-text)]">Policy Test Suite</h2>
          <p className="text-[10px] text-[var(--color-text-faint)] mt-0.5">
            Run OPA test suite against the bundle — <code className="font-mono">nova policy test</code>
          </p>
        </div>
      </div>
      <div className="flex gap-2">
        <input
          aria-label="Policy bundle path (optional)"
          type="text"
          value={bundlePath}
          onChange={e => setBundlePath(e.target.value)}
          placeholder="bundle path (optional, uses default)"
          className={`${FIELD_EDGE} flex-1 text-xs rounded bg-[var(--color-bg-sunken)] px-2.5 py-1.5 font-mono focus:outline-none`}
        />
        <button
          onClick={run}
          disabled={loading || !gate.enabled}
          className="px-3 py-1.5 text-xs rounded border border-[var(--color-accent)] text-[var(--color-accent-on-tint)] bg-[color-mix(in_oklab,var(--color-accent)_10%,transparent)] hover:bg-[color-mix(in_oklab,var(--color-accent)_20%,transparent)] disabled:opacity-40 transition-colors"
        >
          {loading ? <BusyDots label="Run tests" /> : 'Run tests'}
        </button>
        <OperationStatus busy={loading} name="Policy tests" done={result ? (result.backend === 'stub' ? 'Policy tests: opa was not found.' : result.exit_code === -1 ? 'Policy tests: not run.' : noTest ? 'Policy tests: no test ran.' : result.ok ? 'Policy tests passed.' : 'Policy tests failed.') : null} />
      </div>
      <ActionGateNote availability={gate} />
      {err && <ErrorBox message={err} />}
      {result && (
        <div className="space-y-1.5">
          <div className="flex items-center gap-2">
            <span className={clsx(
              'text-[9px] font-mono uppercase tracking-wider px-1.5 py-0.5 rounded',
              result.backend === 'stub' || result.exit_code === -1 || noTest
                ? 'text-[var(--color-status-pending)] bg-[color-mix(in_oklab,var(--color-status-pending)_10%,transparent)]'
                : result.ok
                  ? 'text-[var(--color-status-success)] bg-[color-mix(in_oklab,var(--color-status-success)_10%,transparent)]'
                  : 'text-[var(--color-status-failure)] bg-[color-mix(in_oklab,var(--color-status-failure)_10%,transparent)]',
            )}>
              {result.backend === 'stub' ? 'opa not found' : result.exit_code === -1 ? 'not run' : noTest ? 'no test ran' : result.ok ? 'pass' : 'fail'}
            </span>
            {result.exit_code !== undefined && (
              <span className="text-[10px] text-[var(--color-text-faint)] font-mono">exit {result.exit_code}</span>
            )}
            {result.bundle_path && (
              <span className="text-[10px] text-[var(--color-text-faint)] font-mono truncate">{result.bundle_path}</span>
            )}
          </div>
          <pre className="text-[11px] font-mono text-[var(--color-text-muted)] bg-[var(--color-bg-sunken)] rounded border border-[var(--color-border)] p-3 overflow-x-auto max-h-48 overflow-y-auto whitespace-pre-wrap">
            {result.reason ?? result.output}
          </pre>
        </div>
      )}
    </section>
  );
}

function PolicyExplainPanel() {
  const [decisionId, setDecisionId] = useState('');
  const recent = useSuggestions(async () => (await api.policyRecentDecisions()).decision_ids);
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; decision_id: string; entries: Array<Record<string, unknown>>; count: number; truncated?: boolean } | null>(null);
  const [err, setErr] = useState<string | null>(null);

  // The server bounds the search: it scans the newest part of the audit log and sets
  // `truncated` when it stopped before the oldest entry. "No entries" is only an
  // answer when the whole log was searched.
  const searchedAll = result?.truncated !== true;

  const lookup = useCallback(async () => {
    const id = decisionId.trim();
    if (!id) return;
    setLoading(true);
    setErr(null);
    setResult(null);
    try {
      const r = await api.policyExplain(id);
      // A missing audit log comes back as HTTP 200 with ok:false and no entries: that
      // is not "No entries found for this decision ID".
      if (r.ok === false) {
        setErr((r as { reason?: string }).reason || 'the server reported a failure (ok: false)');
        return;
      }
      setResult(r);
    } catch (e) {
      setErr(readFailureText(e));
    } finally {
      setLoading(false);
    }
  }, [decisionId]);

  const inputClass = `${FIELD_EDGE} flex-1 text-xs rounded bg-[var(--color-bg-sunken)] px-2.5 py-1.5 font-mono focus:outline-none`;

  return (
    <section className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3">
      <div>
        <h2 className="text-xs font-semibold text-[var(--color-text)]">Policy Explain</h2>
        <p className="text-[10px] text-[var(--color-text-faint)] mt-0.5">
          Look up a decision by ID in the dashboard’s audit log. <code className="font-mono">nova policy explain &lt;decision_id&gt;</code> reads
          the hash-chained audit log and may show more.
        </p>
      </div>
      <div className="flex gap-2">
        <SuggestInput
          aria-label="Decision ID"
          value={decisionId}
          onChange={setDecisionId}
          onEnter={lookup}
          suggestions={recent.values}
          placeholder="decision_id (UUID)"
          className={inputClass}
        />
        <button
          onClick={lookup}
          disabled={loading || !decisionId.trim()}
          className="px-3 py-1.5 text-xs rounded border border-[var(--color-accent)] text-[var(--color-accent-on-tint)] bg-[color-mix(in_oklab,var(--color-accent)_10%,transparent)] hover:bg-[color-mix(in_oklab,var(--color-accent)_20%,transparent)] disabled:opacity-40 transition-colors"
        >
          {loading ? <BusyDots label="Explain" /> : 'Explain'}
        </button>
        <OperationStatus busy={loading} name="Policy decision lookup" done={result != null} />
      </div>
      <SuggestionsNotice what="recent decision ids" suggestions={recent} />
      {err && <LoadError what="the decision history" error={err} />}
      {result && (
        <div className="space-y-1.5">
          <p className="text-[10px] text-[var(--color-text-faint)] font-mono">
            {result.count} audit log entr{result.count === 1 ? 'y' : 'ies'} for <span className="text-[var(--color-text)]">{result.decision_id}</span>
          </p>
          {!searchedAll && (
            <p role="status" className="text-xs text-[var(--color-status-pending)]">
              {result.entries.length === 0 ? 'Not found in' : 'Shown from'} the newest part of the audit log
              only: the search stopped before older entries, which were not searched.
            </p>
          )}
          {result.entries.length === 0 ? (
            searchedAll && <EmptyState variant="inline" message="No entries found for this decision ID." />
          ) : (
            <pre className="text-[11px] font-mono text-[var(--color-text-muted)] bg-[var(--color-bg-sunken)] rounded border border-[var(--color-border)] p-3 overflow-x-auto max-h-64 overflow-y-auto whitespace-pre-wrap">
              {JSON.stringify(result.entries, null, 2)}
            </pre>
          )}
        </div>
      )}
    </section>
  );
}

function fmtBytes(n: number): string {
  return n >= 1024 ? `${(n / 1024).toFixed(1)} KB` : `${n} B`;
}

function PolicyInventoryPanel() {
  const [namespace, setNamespace] = useState('');
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; bundle_path: string; rego_files: Array<{ file: string; size_bytes: number }>; policy_db: string; signed_policies: Array<{ version: number; namespace: string; created_at: string }>; truncated?: boolean } | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setErr(null);
    setResult(null);
    try {
      const r = await api.policyList(namespace.trim() || undefined);
      setResult(r);
    } catch (e) {
      setErr(readFailureText(e));
    } finally {
      setLoading(false);
    }
  }, [namespace]);

  const thClass = 'text-left text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)] px-2 py-1';
  const tdClass = 'text-[11px] font-mono text-[var(--color-text-muted)] px-2 py-1 border-t border-[var(--color-border)]';

  return (
    <section className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3">
      <div>
        <h2 className="text-xs font-semibold text-[var(--color-text)]">Policy Inventory</h2>
        <p className="text-[10px] text-[var(--color-text-faint)] mt-0.5">
          Rego bundle files and signed promotion policies — <code className="font-mono">nova policy list</code>
        </p>
      </div>
      <div className="flex gap-2">
        <input
          aria-label="Policy namespace filter (optional)"
          type="text"
          value={namespace}
          onChange={e => setNamespace(e.target.value)}
          placeholder="namespace filter (optional)"
          className={`${FIELD_EDGE} flex-1 text-xs rounded bg-[var(--color-bg-sunken)] px-2.5 py-1.5 font-mono focus:outline-none`}
        />
        <button
          onClick={load}
          disabled={loading}
          className="px-3 py-1.5 text-xs rounded border border-[var(--color-accent)] text-[var(--color-accent-on-tint)] bg-[color-mix(in_oklab,var(--color-accent)_10%,transparent)] hover:bg-[color-mix(in_oklab,var(--color-accent)_20%,transparent)] disabled:opacity-40 transition-colors"
        >
          {loading ? <BusyDots label="Load" /> : 'Load'}
        </button>
        <OperationStatus busy={loading} name="Policy inventory" done={result != null} />
      </div>
      {err && <LoadError what="the policy bundle" error={err} />}
      {result && (
        <div className="space-y-3">
          <div className="space-y-1.5">
            <p className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">Rego files</p>
            <p className="text-[10px] text-[var(--color-text-faint)] font-mono truncate">{result.bundle_path}</p>
            {result.rego_files.length === 0 ? (
              <p className="text-xs text-[var(--color-text-faint)]">(none)</p>
            ) : (
              <table className="w-full bg-[var(--color-bg-sunken)] rounded border border-[var(--color-border)]">
                <thead>
                  <tr>
                    <th className={thClass}>file</th>
                    <th className={thClass}>size</th>
                  </tr>
                </thead>
                <tbody>
                  {result.rego_files.map(f => (
                    <tr key={f.file}>
                      <td className={tdClass}>{f.file}</td>
                      <td className={tdClass}>{fmtBytes(f.size_bytes)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
          <div className="space-y-1.5">
            <p className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">Signed promotion policies{result.truncated && result.signed_policies.length > 0 && ' — partial list, more exist'}</p>
            <p className="text-[10px] text-[var(--color-text-faint)] font-mono truncate">{result.policy_db}</p>
            {result.signed_policies.length === 0 ? (
              // A cut list proves nothing about what it left out: no "(none)" then.
              result.truncated ? (
                <PartNotice role="note" testId="signed-policies-part" shown="Partial:">
                  the server cut this list and sent no signed policy.
                </PartNotice>
              ) : (
                <p className="text-xs text-[var(--color-text-faint)]">(none)</p>
              )
            ) : (
              <table className="w-full bg-[var(--color-bg-sunken)] rounded border border-[var(--color-border)]">
                <thead>
                  <tr>
                    <th className={thClass}>version</th>
                    <th className={thClass}>namespace</th>
                    <th className={thClass}>created_at</th>
                  </tr>
                </thead>
                <tbody>
                  {result.signed_policies.map(p => (
                    <tr key={`${p.namespace}-${p.version}`}>
                      <td className={tdClass}>{p.version}</td>
                      <td className={tdClass}>{p.namespace}</td>
                      <td className={tdClass}>{p.created_at}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </div>
      )}
    </section>
  );
}

function PolicySignPanel() {
  const signGate = useActionAvailability(FEATURE_CAPABILITY.policySign);
  const [keyPath, setKeyPath] = useState('');
  const [certPath, setCertPath] = useState('');
  const [proposers, setProposers] = useState('');
  const [approvers, setApprovers] = useState('');
  const [bypassHours, setBypassHours] = useState('24');
  const [submitting, setSubmitting] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; version: number; proposers: string[]; approvers: string[]; bypass_valid_hours: number; policy_db: string } | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const splitSubjects = (s: string) => s.split(',').map(x => x.trim()).filter(Boolean);

  const [confirming, setConfirming] = useState(false);

  const sign = useCallback(async () => {
    setConfirming(false);
    setSubmitting(true);
    setErr(null);
    setResult(null);
    try {
      const r = await api.policySign({
        key_path: keyPath.trim(),
        cert_path: certPath.trim(),
        proposer_subjects: splitSubjects(proposers),
        approver_subjects: splitSubjects(approvers),
        ...(bypassHours.trim() ? { bypass_valid_hours: parseInt(bypassHours, 10) } : {}),
      });
      setResult(r);
    } catch (e) {
      setErr(readFailureText(e));
    } finally {
      setSubmitting(false);
    }
  }, [keyPath, certPath, proposers, approvers, bypassHours]);

  const hours = bypassHours.trim();
  const command = novaCommand('nova policy sign', {
    options: [
      ['--key', pathWord(keyPath.trim(), 'key.pem')],
      ['--cert', pathWord(certPath.trim(), 'cert.pem')],
      ['--proposer-subjects', orPlaceholder(splitSubjects(proposers).join(','), 'proposers')],
      ['--approver-subjects', orPlaceholder(splitSubjects(approvers).join(','), 'approvers')],
      hours && hours !== '24' ? ['--bypass-valid-hours', hours] : null,
    ],
  });

  const inputClass =
    `${FIELD_EDGE} w-full text-xs rounded bg-[var(--color-bg-sunken)] px-2 py-1.5 font-mono focus:outline-none`;
  const labelClass =
    'text-[10px] text-[var(--color-text-faint)] font-mono uppercase tracking-wider';

  return (
    <section className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-3">
      <div>
        <h2 className="text-xs font-semibold text-[var(--color-text)]">Sign Promotion Policy</h2>
        <p className="text-[10px] text-[var(--color-text-faint)] mt-0.5">
          Create a versioned ECDSA-signed maker-checker policy — <code className="font-mono">nova policy sign</code>
        </p>
      </div>
      <div className="grid grid-cols-2 gap-3">
        <div className="space-y-1">
          <label className={labelClass}>Key path</label>
          <input
            aria-label="Signing key path"
            type="text"
            value={keyPath}
            onChange={e => setKeyPath(e.target.value)}
            placeholder="~/.novafabric/keys/policy.key"
            className={inputClass}
          />
        </div>
        <div className="space-y-1">
          <label className={labelClass}>Cert path</label>
          <input
            aria-label="Certificate path"
            type="text"
            value={certPath}
            onChange={e => setCertPath(e.target.value)}
            placeholder="~/.novafabric/keys/policy.crt"
            className={inputClass}
          />
        </div>
      </div>
      <div className="grid grid-cols-2 gap-3">
        <div className="space-y-1">
          <label className={labelClass}>Proposer subjects (comma-separated)</label>
          <input
            aria-label="Proposer subjects (comma-separated)"
            type="text"
            value={proposers}
            onChange={e => setProposers(e.target.value)}
            placeholder="alice, bob"
            className={inputClass}
          />
        </div>
        <div className="space-y-1">
          <label className={labelClass}>Approver subjects (comma-separated)</label>
          <input
            aria-label="Approver subjects (comma-separated)"
            type="text"
            value={approvers}
            onChange={e => setApprovers(e.target.value)}
            placeholder="carol, dave"
            className={inputClass}
          />
        </div>
      </div>
      <div className="grid grid-cols-2 gap-3">
        <div className="space-y-1">
          <label className={labelClass}>Bypass valid hours</label>
          <input
            aria-label="Bypass valid hours"
            type="number"
            min={1}
            max={168}
            value={bypassHours}
            onChange={e => setBypassHours(e.target.value)}
            placeholder="24"
            className={inputClass}
          />
        </div>
      </div>
      <ConfirmDialog
        open={confirming}
        title="Replace the promotion policy?"
        description="The new signed version decides who may propose and approve a promotion from now on."
        cliEquivalent={command}
        tone="destructive"
        confirmLabel="Sign and replace"
        onConfirm={sign}
        onCancel={() => setConfirming(false)}
      />
      <button
        onClick={() => setConfirming(true)}
        disabled={submitting || !signGate.enabled}
        className={clsx(
          'text-xs font-mono px-4 py-1.5 rounded border transition-colors',
          submitting
            ? 'border-[var(--color-border)] text-[var(--color-text-faint)] cursor-wait'
            : 'border-[var(--color-accent)] text-[var(--color-accent)] hover:bg-[var(--color-accent)] hover:text-[var(--color-accent-fg)]',
        )}
      >
        {submitting ? 'signing…' : 'Sign & Store'}
      </button>
      <OperationStatus
        busy={submitting}
        name="Policy signing"
        done={result ? (result.ok === false ? 'Policy signing failed.' : `Policy signing: stored as version ${result.version}.`) : null}
      />
      <ActionGateNote availability={signGate} />
      <CliEquivalent command={command} />
      {err && <ErrorBox message={err} />}
      {result && (
        <div className="rounded border border-[color-mix(in_oklab,var(--color-status-success)_35%,transparent)] bg-[color-mix(in_oklab,var(--color-status-success)_8%,transparent)] px-3 py-2 space-y-1">
          <p className="text-xs text-[var(--color-status-success)] font-mono">
            Policy signed and stored: version {result.version}
          </p>
          <p className="text-[10px] text-[var(--color-text-muted)] font-mono">
            proposers: {result.proposers.join(', ')} · approvers: {result.approvers.join(', ')} · bypass {result.bypass_valid_hours}h
          </p>
          <p className="text-[10px] text-[var(--color-text-faint)] font-mono truncate">{result.policy_db}</p>
        </div>
      )}
    </section>
  );
}

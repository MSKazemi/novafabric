/**
 * ADR-0174 — redaction x-ray for one capsule.
 *
 * A heat overlay of field-protection state across the capsule's field paths,
 * plus the coverage meter. ADR-0174 §1 invariant, enforced by the payload
 * itself: paths and states only — a field VALUE is never fetched or shown.
 * §5: a field with no scan metadata reads `unknown`, never asserted as clear.
 */
import { useMemo, useState } from 'react';
import { api, type FieldState, type XRayReport } from '../../../../lib/api';
import { useMutation } from '../../../../lib/useMutation';
import { SuggestInput } from '../../../ui/SuggestInput';
import { Badge, type BadgeTone } from '../../../ui/primitives';
import PanelScaffold from '../../PanelScaffold';
import ToggleButton from '../../../ui/primitives/ToggleButton';
import CapabilityGate from '../../../ui/CapabilityGate';
import { FEATURE_CAPABILITY } from '../../../../lib/featureGate';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import EmptyState from '../../../ui/EmptyState';
import { useSpokenEnd } from '@/components/ui/useStartAnnouncement';
import { wholePercent } from '../../../../lib/chartFormat';
import { useCapsulePath } from '../../../../lib/useCapsulePath';
import { novaCommand, pathWord } from '../../../../lib/shell';
import CliEquivalent from '../../../ui/CliEquivalent';

const STATE_TONE: Record<FieldState, BadgeTone> = {
  clear: 'neutral',
  redacted: 'success',
  secret_scrubbed: 'accent',
  never_captured: 'info',
  unknown: 'pending',
};

const STATE_SWATCH: Record<FieldState, string> = {
  clear: 'bg-[var(--color-faint-tint)]',
  redacted: 'bg-[var(--color-success-tint)]',
  secret_scrubbed: 'bg-[var(--color-accent-tint-strong)]',
  never_captured: 'bg-[color-mix(in_oklab,var(--color-edge-derived-from)_18%,transparent)]',
  unknown: 'bg-[var(--color-pending-tint)]',
};

const STATE_HINT: Record<FieldState, string> = {
  clear: 'captured verbatim (not sensitive)',
  redacted: 'value present but masked by policy',
  secret_scrubbed: 'detected secret, removed',
  never_captured: 'not captured by design (ADR-0021 §4)',
  unknown: 'scan metadata absent — never asserted as clear',
};

const ORDER: FieldState[] = [
  'unknown',
  'secret_scrubbed',
  'redacted',
  'never_captured',
  'clear',
];

function CoverageMeter({ report }: { report: XRayReport }) {
  if (report.coverage === null) {
    return (
      <EmptyState variant="line" message="No sensitive surface detected — coverage is undefined rather than 100%." />
    );
  }
  const pct = wholePercent(report.coverage);
  const tone =
    pct === 100
      ? 'var(--color-status-success)'
      : pct >= 80
        ? 'var(--color-status-pending)'
        : 'var(--color-status-failure)';
  return (
    <div className="space-y-1">
      <div className="flex items-baseline justify-between text-2xs font-mono">
        <span className="text-[var(--color-text-faint)] uppercase tracking-wider">
          protection coverage
        </span>
        <span className="tabular-nums text-[var(--color-text)]">
          {report.sensitive_protected} / {report.sensitive_total} sensitive fields · {pct}%
        </span>
      </div>
      <div
        className="h-1.5 rounded-full bg-[var(--color-bg-sunken)] overflow-hidden"
        role="meter"
        aria-valuenow={pct}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-label="Protection coverage"
      >
        <div className="h-full rounded-full" style={{ width: `${pct}%`, background: tone }} />
      </div>
    </div>
  );
}

/**
 * #283: the panel calls its route only when the server may serve it
 * (`trust_surfaces` in /api/version); otherwise the shared "not available here" state.
 */
export default function RedactionXrayPanel({ runIds }: { runIds: string[] }) {
  return (
    <CapabilityGate gate={FEATURE_CAPABILITY.redactionXray}>
      <RedactionXrayPanelBody runIds={runIds} />
    </CapabilityGate>
  );
}

function RedactionXrayPanelBody({ runIds }: { runIds: string[] }) {
  const [runId, setRunId] = useState('');
  const [filter, setFilter] = useState<FieldState | 'all'>('all');
  const xray = useMutation<[string], XRayReport>(api.getRunRedactionXray, {
    silentSuccess: true,
  });
  // The id the result on screen was asked for: hidden once the field names another.
  const [askedFor, setAskedFor] = useState('');
  const report = askedFor === runId.trim() ? xray.result : null;
  // Read once the field names a listed run, or the one asked for.
  const id = runId.trim();
  const capsulePath = useCapsulePath(askedFor === id || runIds.includes(id) ? id : null);
  const fields = xray.result?.fields.length ?? 0;
  useSpokenEnd(xray.pending, xray.result && !xray.error
    ? (fields === 0 ? 'Redaction X-ray: no scan metadata for this capsule.' : `Redaction X-ray: ${fields} field${fields === 1 ? '' : 's'}.`)
    : null);
  const ask = () => {
    const id = runId.trim();
    if (!id) return;
    setAskedFor(id);
    void xray.run(id);
  };

  const shown = useMemo(
    () => (report ? report.fields.filter((f) => filter === 'all' || f.state === filter) : []),
    [report, filter],
  );

  return (
    <PanelScaffold
      id="redaction-xray"
      title="Redaction X-Ray"
      capBadge="ADR-0174"
      subtitle="Field-protection overlay. Paths and states only — a field value is never returned by this API."
      form={(submit) => (
        <SuggestInput
          aria-label="Run ID for the redaction X-ray"
          value={runId}
          onChange={setRunId}
          suggestions={runIds}
          onEnter={submit}
          placeholder="capsule run_id"
          className={`${FIELD_EDGE} w-full text-xs rounded bg-[var(--color-bg-sunken)] px-2.5 py-1.5 font-mono focus:outline-none`}
        />
      )}
      onSubmit={ask}
      submitLabel="Scan fields"
      submitDisabled={!runId.trim()}
      pending={xray.pending}
      error={xray.error}
    >
      <CliEquivalent command={novaCommand('nova redaction-xray', { options: [['--capsule', pathWord(capsulePath)]] })} />
      {report && (
        <div className="space-y-3">
          <CoverageMeter report={report} />

          {/* Legend doubles as the state filter */}
          <div className="flex flex-wrap items-center gap-1.5">
            <ToggleButton
              onClick={() => setFilter('all')}
              pressed={filter === 'all'}
              className="text-2xs px-1.5 py-px"
            >
              all {report.fields.length}
            </ToggleButton>
            {ORDER.filter((s) => (report.counts[s] ?? 0) > 0).map((state) => (
              <ToggleButton
                key={state}
                onClick={() => setFilter(filter === state ? 'all' : state)}
                pressed={filter === state}
                title={STATE_HINT[state]}
                className="flex items-center gap-1 text-2xs px-1.5 py-px"
              >
                <span
                  aria-hidden="true"
                  className={`inline-block w-2 h-2 rounded-sm ${STATE_SWATCH[state]}`}
                />
                <span className="text-[var(--color-text-muted)]">{state.replace('_', ' ')}</span>
                <span className="font-mono tabular-nums text-[var(--color-text-faint)]">
                  {report.counts[state]}
                </span>
              </ToggleButton>
            ))}
          </div>

          {report.fields.length === 0 ? (
            <EmptyState variant="line" message="No scan metadata for this capsule — it was captured without the masking pipeline. “Nothing was scanned” is a real answer, not an error." className="italic py-2" />
          ) : (
            <div className="max-h-72 overflow-y-auto rounded border border-[var(--color-border)]">
              {shown.map((field) => (
                <div
                  key={field.path}
                  className={`flex items-center justify-between gap-2 px-2.5 py-1 border-b border-[var(--color-border)] last:border-0 ${STATE_SWATCH[field.state]}`}
                  title={STATE_HINT[field.state]}
                >
                  <code className="text-[11px] font-mono text-[var(--color-text)] truncate">
                    {field.path}
                  </code>
                  <Badge tone={STATE_TONE[field.state]}>{field.state.replace('_', ' ')}</Badge>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </PanelScaffold>
  );
}

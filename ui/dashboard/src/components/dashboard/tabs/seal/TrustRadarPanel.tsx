/**
 * ADR-0173 — trust radar for one capsule.
 *
 * Renders the shipped `/api/runs/{id}/trust-radar` projection as a polar glyph
 * plus a per-axis table. The honesty contract is the point of the view: an
 * axis the capsule cannot evidence reads `n/a` (unverified), never `fail`.
 */
import { useState } from 'react';
import { api, type TrustRadar, type RadarVerdict } from '../../../../lib/api';
import { useMutation } from '../../../../lib/useMutation';
import { SuggestInput } from '../../../ui/SuggestInput';
import TrustRadarGlyph from '../../../ui/TrustRadarGlyph';
import { Badge, type BadgeTone } from '../../../ui/primitives';
import PanelScaffold from '../../PanelScaffold';
import CapabilityGate from '../../../ui/CapabilityGate';
import { FEATURE_CAPABILITY } from '../../../../lib/featureGate';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import { useSpokenEnd } from '@/components/ui/useStartAnnouncement';
import { wholePercent } from '../../../../lib/chartFormat';
import { useCapsulePath } from '../../../../lib/useCapsulePath';
import { novaCommand, pathWord } from '../../../../lib/shell';
import CliEquivalent from '../../../ui/CliEquivalent';

const VERDICT_TONE: Record<RadarVerdict, BadgeTone> = {
  attested: 'success',
  partial: 'pending',
  critical: 'danger',
  unsealed: 'neutral',
};

const VERDICT_HINT: Record<RadarVerdict, string> = {
  attested: 'sealed — every applicable guarantee met',
  partial: 'sealed, no seal-integrity failure, but some guarantee is not fully met',
  critical: 'a seal-integrity guarantee (signature / log integrity) failed',
  unsealed: 'no signature guarantee — this capsule cannot be attested',
};

const AXIS_STATE_TONE: Record<string, BadgeTone> = {
  ok: 'success',
  warn: 'pending',
  fail: 'danger',
  na: 'neutral',
};

/**
 * #283: the panel calls its route only when the server may serve it
 * (`trust_surfaces` in /api/version); otherwise the shared "not available here" state.
 */
export default function TrustRadarPanel({ runIds }: { runIds: string[] }) {
  return (
    <CapabilityGate gate={FEATURE_CAPABILITY.trustRadar}>
      <TrustRadarPanelBody runIds={runIds} />
    </CapabilityGate>
  );
}

function TrustRadarPanelBody({ runIds }: { runIds: string[] }) {
  const [runId, setRunId] = useState('');
  const radar = useMutation<[string], TrustRadar>(api.getRunTrustRadar, {
    silentSuccess: true,
  });
  // The id the result on screen was asked for: hidden once the field names another.
  const [askedFor, setAskedFor] = useState('');
  const result = askedFor === runId.trim() ? radar.result : null;
  // Read once the field names a listed run, or the one asked for.
  const id = runId.trim();
  const capsulePath = useCapsulePath(askedFor === id || runIds.includes(id) ? id : null);
  useSpokenEnd(radar.pending, radar.result && !radar.error ? `Trust radar: ${radar.result.verdict}.` : null);
  const ask = () => {
    const id = runId.trim();
    if (!id) return;
    setAskedFor(id);
    void radar.run(id);
  };

  return (
    <PanelScaffold
      id="trust-radar"
      title="Trust Radar"
      capBadge="ADR-0173"
      subtitle="Which trust guarantees this capsule can actually evidence. An unverifiable guarantee reads n/a — never fail."
      form={(submit) => (
        <SuggestInput
          aria-label="Run ID for the trust radar"
          value={runId}
          onChange={setRunId}
          suggestions={runIds}
          onEnter={submit}
          placeholder="capsule run_id"
          className={`${FIELD_EDGE} w-full text-xs rounded bg-[var(--color-bg-sunken)] px-2.5 py-1.5 font-mono focus:outline-none`}
        />
      )}
      onSubmit={ask}
      submitLabel="Plot radar"
      submitDisabled={!runId.trim()}
      pending={radar.pending}
      error={radar.error}
    >
      <CliEquivalent command={novaCommand('nova trust-radar', { options: [['--capsule', pathWord(capsulePath)]] })} />
      {result && (
        <div className="space-y-3">
          <div className="flex items-center gap-2">
            <Badge tone={VERDICT_TONE[result.verdict]} dot>
              {result.verdict}
            </Badge>
            <span className="text-2xs text-[var(--color-text-faint)]">
              {VERDICT_HINT[result.verdict]}
            </span>
          </div>

          {(result.not_covered_by_seal?.length ?? 0) > 0 && (
            <p data-testid="radar-not-covered" className="text-[10px] text-[var(--color-status-pending)] break-all">
              Not covered by the seal ({result.not_covered_by_seal!.length}): {result.not_covered_by_seal!.slice(0, 10).join(', ')}
            </p>
          )}
          {result.seal_coverage && (
            <p className="text-[10px] text-[var(--color-status-pending)]">{result.seal_coverage}</p>
          )}

          <div className="flex flex-wrap items-start gap-8">
            {/* Give the glyph real room — its perimeter labels need the margin,
                and a trust verdict deserves to be readable at a glance. */}
            <div className="shrink-0 py-2">
              <TrustRadarGlyph axes={result.axes} size={320} />
            </div>

            <table className="text-[11px] font-mono flex-1 min-w-[18rem]">
              <thead>
                <tr className="text-2xs uppercase tracking-wider text-[var(--color-text-faint)] border-b border-[var(--color-border)]">
                  <th className="text-left font-medium py-1">guarantee</th>
                  <th className="text-right font-medium py-1">reach</th>
                  <th className="text-right font-medium py-1">state</th>
                </tr>
              </thead>
              <tbody>
                {result.axes.map((axis) => (
                  <tr key={axis.key} className="border-b border-[var(--color-border)] last:border-0">
                    <td className="py-1 text-[var(--color-text)]">{axis.label}</td>
                    <td className="py-1 text-right tabular-nums text-[var(--color-text-muted)]">
                      {axis.value === null ? '—' : `${wholePercent(axis.value)}%`}
                    </td>
                    <td className="py-1 text-right">
                      <Badge tone={AXIS_STATE_TONE[axis.state] ?? 'neutral'}>
                        {axis.state === 'na' ? 'n/a' : axis.state}
                      </Badge>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </PanelScaffold>
  );
}

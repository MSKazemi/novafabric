// Manual risk classification (nova classify run). Extracted verbatim from
// GovernanceTab.tsx (dashboard-modernization split).
import { useAskedFor } from '../../../../lib/useAskedFor';
import { useCallback, useState } from 'react';
import { clsx } from 'clsx';
import { api } from '../../../../lib/api';
import CopyButton from '../../../ui/CopyButton';
import { EU_TIER_CONFIG, NIST_IMPACT_CONFIG } from './tiers';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import ActionGateNote, { useActionAvailability } from '../../../ui/ActionGateNote';
import { FEATURE_CAPABILITY } from '../../../../lib/featureGate';
import { ErrorBox } from '../../helpers';
import OperationStatus from '@/components/ui/OperationStatus';
import CliEquivalent from '@/components/ui/CliEquivalent';
import { novaCommand, orPlaceholder } from '@/lib/shell';

export default function ManualClassifyPanel() {
  const [name, setName] = useState('');
  const gate = useActionAvailability(FEATURE_CAPABILITY.classifyManual);
  const [description, setDescription] = useState('');
  const [useCaseDomain, setUseCaseDomain] = useState('');
  const [deploymentContext, setDeploymentContext] = useState('');
  const [usesBiometrics, setUsesBiometrics] = useState(false);
  const [affectsFundamentalRights, setAffectsFundamentalRights] = useState(false);
  const [isGeneralPurpose, setIsGeneralPurpose] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const asked = useAskedFor([name, description, useCaseDomain, deploymentContext,
    usesBiometrics, affectsFundamentalRights, isGeneralPurpose]);
  const [answer, setResult] = useState<Record<string, unknown> | null>(null);
  const result = asked.matches ? answer : null;

  const run = useCallback(async () => {
    if (!name.trim() || !description.trim()) return;
    setLoading(true);
    setError(null);
    setResult(null);
    asked.remember();
    try {
      const res = await api.classifyManual({
        name: name.trim(),
        description: description.trim(),
        use_case_domain: useCaseDomain.trim(),
        deployment_context: deploymentContext.trim(),
        uses_biometrics: usesBiometrics,
        affects_fundamental_rights: affectsFundamentalRights,
        is_general_purpose: isGeneralPurpose,
      });
      setResult(res.classification);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [name, description, useCaseDomain, deploymentContext, usesBiometrics, affectsFundamentalRights, isGeneralPurpose]);

  const command = novaCommand('nova classify run', {
    options: [
      ['--name', orPlaceholder(name.trim(), 'name')],
      ['--domain', orPlaceholder(useCaseDomain.trim(), 'domain')],
      ['--context', orPlaceholder(deploymentContext.trim(), 'context')],
      ['--description', orPlaceholder(description.trim(), 'description')],
      usesBiometrics && '--biometrics',
      affectsFundamentalRights && '--affects-rights',
      isGeneralPurpose && '--general-purpose',
    ],
  });

  const inputClass =
    `${FIELD_EDGE} text-xs rounded bg-[var(--color-bg-sunken)] px-2 py-1.5 font-mono focus:outline-none`;
  const textareaClass =
    `${FIELD_EDGE} w-full text-[10px] rounded bg-[var(--color-bg-sunken)] px-2.5 py-2 font-mono focus:outline-none resize-y min-h-[80px]`;

  const euTier = typeof result?.eu_ai_act_tier === 'string' ? result.eu_ai_act_tier : null;
  // The server's ClassificationResult names these `nist_rmf_impact` and `omb_flags` (a list);
  // reading `nist_rmf_level` / `omb_tier` meant they never showed (review frontend-dashboard-19).
  const nistLevel = typeof result?.nist_rmf_impact === 'string' ? result.nist_rmf_impact : null;
  const ombFlags = Array.isArray(result?.omb_flags) ? (result.omb_flags as unknown[]).map(String) : [];
  const ombTier = ombFlags.length > 0 ? ombFlags.join(', ') : null;
  const rationale = typeof result?.rationale === 'string' ? result.rationale : null;
  const euConfig = euTier ? (EU_TIER_CONFIG[euTier] ?? { label: euTier, colorClass: 'text-[var(--color-text-muted)]' }) : null;
  const nistConfig = nistLevel ? (NIST_IMPACT_CONFIG[nistLevel] ?? { label: nistLevel, colorClass: 'text-[var(--color-text-muted)]' }) : null;

  return (
    <section className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-4">
      <div className="flex items-center justify-between">
        <div>
          <h3 className="text-xs font-semibold text-[var(--color-text)]">Manual Risk Classification</h3>
          <p className="text-[10px] text-[var(--color-text-faint)] mt-0.5">
            Classify an AI system from a manual description — <code className="font-mono">nova classify run</code>
          </p>
        </div>
      </div>

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <div className="space-y-1">
          <label className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">
            Name
          </label>
          <input
            aria-label="System name"
            type="text"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="my-ai-system"
            className={inputClass + ' w-full'}
          />
        </div>
        <div className="space-y-1">
          <label className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">
            Use case domain
          </label>
          <input
            aria-label="Use case domain"
            type="text"
            value={useCaseDomain}
            onChange={(e) => setUseCaseDomain(e.target.value)}
            placeholder="finance, healthcare, general"
            className={inputClass + ' w-full'}
          />
        </div>
      </div>

      <div className="space-y-1">
        <label className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">
          Description
        </label>
        <textarea
          aria-label="System description"
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          placeholder="What the system does, who uses it, and how decisions affect people."
          className={textareaClass}
        />
      </div>

      <div className="space-y-1">
        <label className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">
          Deployment context
        </label>
        <input
          aria-label="Deployment context"
          type="text"
          value={deploymentContext}
          onChange={(e) => setDeploymentContext(e.target.value)}
          placeholder="credit_scoring"
          className={inputClass + ' w-full'}
        />
      </div>

      <div className="flex items-center gap-4 flex-wrap">
        <label className="flex items-center gap-1.5 text-[10px] font-mono text-[var(--color-text-muted)] cursor-pointer">
          <input
            type="checkbox"
            checked={usesBiometrics}
            onChange={(e) => setUsesBiometrics(e.target.checked)}
            className="accent-[var(--color-accent)]"
          />
          uses biometrics
        </label>
        <label className="flex items-center gap-1.5 text-[10px] font-mono text-[var(--color-text-muted)] cursor-pointer">
          <input
            type="checkbox"
            checked={affectsFundamentalRights}
            onChange={(e) => setAffectsFundamentalRights(e.target.checked)}
            className="accent-[var(--color-accent)]"
          />
          affects fundamental rights
        </label>
        <label className="flex items-center gap-1.5 text-[10px] font-mono text-[var(--color-text-muted)] cursor-pointer">
          <input
            type="checkbox"
            checked={isGeneralPurpose}
            onChange={(e) => setIsGeneralPurpose(e.target.checked)}
            className="accent-[var(--color-accent)]"
          />
          general purpose
        </label>
      </div>

      <button
        onClick={run}
        disabled={loading || !name.trim() || !description.trim() || !gate.enabled}
        className={clsx(
          'text-xs font-mono px-4 py-1.5 rounded border transition-colors',
          loading || !name.trim() || !description.trim() || !gate.enabled
            ? 'border-[var(--color-border)] text-[var(--color-text-faint)] cursor-not-allowed'
            : 'border-[var(--color-accent)] text-[var(--color-accent)] hover:bg-[var(--color-accent)] hover:text-[var(--color-accent-fg)]',
        )}
      >
        {loading ? 'classifying…' : 'Classify'}
      </button>
      <ActionGateNote availability={gate} />
      <CliEquivalent command={command} />

      <OperationStatus busy={loading} name="Classification" done={result != null} />
      {error && (
        <ErrorBox size="compact" message={error} />
      )}

      {result && (
        <div className="space-y-3">
          {/* Primary tier badges */}
          <div className="flex items-center gap-3 flex-wrap">
            {euConfig && (
              <div className={clsx('text-xs font-mono font-bold px-3 py-1.5 rounded border', euConfig.colorClass)}>
                EU AI Act: {euConfig.label}
              </div>
            )}
            {nistConfig && (
              <div className={clsx('text-xs font-mono font-bold px-2 py-1 rounded', nistConfig.colorClass)}>
                NIST RMF: {nistConfig.label}
              </div>
            )}
            {ombTier && (
              <div className="text-xs font-mono px-2 py-1 rounded border border-[var(--color-border)] text-[var(--color-text-muted)]">
                OMB M-24-10: {ombTier}
              </div>
            )}
          </div>

          {rationale && (
            <div className="space-y-1">
              <p className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">Rationale</p>
              <pre className="text-[10px] font-mono bg-[var(--color-bg-sunken)] rounded border border-[var(--color-border)] p-2.5 whitespace-pre-wrap text-[var(--color-text-muted)] max-h-40 overflow-auto">
                {rationale}
              </pre>
            </div>
          )}

          {/* Full JSON */}
          <div className="flex items-center justify-between">
            <span className="text-[10px] text-[var(--color-text-faint)]">Full classification JSON</span>
            <CopyButton text={JSON.stringify(result, null, 2)} label="JSON" />
          </div>
        </div>
      )}
    </section>
  );
}

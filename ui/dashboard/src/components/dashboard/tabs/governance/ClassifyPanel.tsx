// Risk classification from a capsule (ADR-0056) + result display. Extracted
// verbatim from GovernanceTab.tsx (dashboard-modernization split).
import { useAskedFor } from '../../../../lib/useAskedFor';
import { novaCommand, type CommandWord } from '../../../../lib/shell';
import { useCapsuleWord } from '../../../../lib/useCapsulePath';
import { useCallback, useState } from 'react';
import { clsx } from 'clsx';
import { api } from '../../../../lib/api';
import { SuggestInput } from '../../../ui/SuggestInput';
import CopyButton from '../../../ui/CopyButton';
import { EU_TIER_CONFIG, NIST_IMPACT_CONFIG, VOCAB_OPTIONS } from './tiers';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import { ErrorBox } from '../../helpers';
import SealStatusNotice from '../../../ui/SealStatusNotice';
import OperationStatus from '@/components/ui/OperationStatus';

// ── Classification result display ─────────────────────────────────────────────

interface ClassifyResult {
  eu_ai_act_tier: string;
  eu_ai_act_role: string;
  eu_ai_act_annex_iii_items: Array<{ item_id: string; description: string; citation: string }>;
  nist_rmf_impact: string;
  omb_flags: string[];
  rationale: string;
  citations: string[];
  vocabulary_version: string;
}

function ClassifyResultPanel({
  result,
  capsule,
}: {
  result: ClassifyResult;
  capsule: CommandWord;
}) {
  const euConfig = EU_TIER_CONFIG[result.eu_ai_act_tier] ?? { label: result.eu_ai_act_tier, colorClass: 'text-[var(--color-text-muted)]' };
  const nistConfig = NIST_IMPACT_CONFIG[result.nist_rmf_impact] ?? { label: result.nist_rmf_impact, colorClass: 'text-[var(--color-text-muted)]' };
  const cliCmd = novaCommand('nova classify from-capsule', { args: [capsule] });

  return (
    <div className="space-y-3">
      {/* Primary tier badges */}
      <div className="flex items-center gap-3 flex-wrap">
        <div className={clsx('text-xs font-mono font-bold px-3 py-1.5 rounded border', euConfig.colorClass)}>
          EU AI Act: {euConfig.label}
        </div>
        <div className={clsx('text-xs font-mono font-bold px-2 py-1 rounded', nistConfig.colorClass)}>
          NIST RMF: {nistConfig.label} impact
        </div>
        {result.omb_flags.length > 0 && (
          <div className="text-xs font-mono px-2 py-1 rounded border border-[var(--color-border)] text-[var(--color-text-muted)]">
            OMB: {result.omb_flags.join(', ')}
          </div>
        )}
        {result.omb_flags.length === 0 && (
          <div className="text-xs font-mono px-2 py-1 rounded border border-[var(--color-border)] text-[var(--color-text-faint)]">
            OMB: no flags
          </div>
        )}
      </div>

      {/* Role */}
      <div className="flex items-center gap-2 text-[10px] text-[var(--color-text-faint)] font-mono">
        <span>role: {result.eu_ai_act_role}</span>
        <span className="opacity-40">·</span>
        <span className="truncate">vocabularies: {result.vocabulary_version}</span>
      </div>

      {/* Rationale */}
      <div className="space-y-1">
        <p className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">Rationale</p>
        <pre className="text-[10px] font-mono bg-[var(--color-bg-sunken)] rounded border border-[var(--color-border)] p-2.5 whitespace-pre-wrap text-[var(--color-text-muted)] max-h-40 overflow-auto">
          {result.rationale}
        </pre>
      </div>

      {/* Matched Annex III items */}
      {result.eu_ai_act_annex_iii_items.length > 0 && (
        <div className="space-y-1">
          <p className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">
            Matched Annex III items
          </p>
          <ul className="space-y-1">
            {result.eu_ai_act_annex_iii_items.map((item) => (
              <li
                key={item.item_id}
                className="text-[10px] font-mono rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] px-2.5 py-1.5 space-y-0.5"
              >
                <span className="text-[var(--color-text)]">[{item.item_id}] {item.description}</span>
                <span className="block text-[var(--color-text-faint)]">{item.citation}</span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* CLI equivalent */}
      <div className="space-y-1">
        <p className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">CLI equivalent</p>
        <div className="relative rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] pl-3 pr-24 py-2">
          <pre className="text-[10px] font-mono text-[var(--color-text-muted)] whitespace-pre-wrap break-words">{cliCmd}</pre>
          <div className="absolute top-1.5 right-1.5">
            <CopyButton text={cliCmd} label="CLI" />
          </div>
        </div>
        <p className="text-2xs text-[var(--color-text-faint)]">
          Note: dashboard classification uses minimal capsule metadata. For detailed results, describe the system in a file and run{' '}
          <code className="font-mono">nova classify run --input system.yaml</code>.
        </p>
      </div>
    </div>
  );
}

// ── Risk Classification panel ─────────────────────────────────────────────────

export default function ClassifyPanel({ runIds }: { runIds: string[] }) {
  const [runId, setRunId] = useState('');
  const [vocabulary, setVocabulary] = useState('eu-ai-act/2024.1.0');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const asked = useAskedFor([runId, vocabulary]);
  const [answer, setResult] = useState<ClassifyResult | null>(null);
  const result = asked.matches ? answer : null;
  const capsule = useCapsuleWord(runId, runIds, result ? runId.trim() : '');
  // The answer's seal status, kept beside the tier it qualifies.
  const [seal, setSeal] = useState<unknown>(null);

  const run = useCallback(async () => {
    const id = runId.trim();
    if (!id) return;
    setLoading(true);
    setError(null);
    setResult(null);
    asked.remember();
    setSeal(null);
    try {
      const res = await api.classifyFromCapsule(id, vocabulary);
      setResult(res.result as unknown as ClassifyResult);
      setSeal(res);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [runId, vocabulary]);

  const inputClass =
    `${FIELD_EDGE} text-xs rounded bg-[var(--color-bg-sunken)] px-2 py-1.5 font-mono focus:outline-none`;

  return (
    <section className="rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-raised)] p-4 space-y-4">
      <div className="flex items-center justify-between">
        <div>
          <h3 className="text-xs font-semibold text-[var(--color-text)]">Risk Classification</h3>
          <p className="text-[10px] text-[var(--color-text-faint)] mt-0.5">
            ADR-0056 · EU AI Act 2024/1689 · NIST AI RMF 600-1 · OMB M-24-10
          </p>
        </div>
        <span className="text-2xs font-mono uppercase tracking-wider px-1.5 py-0.5 rounded border border-[var(--color-border)] text-[var(--color-text-faint)]">
          ADR-0056
        </span>
      </div>

      <div className="grid grid-cols-2 gap-2">
        <div className="space-y-1">
          <label className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">
            Capsule run ID
          </label>
          <SuggestInput
            aria-label="Capsule run ID"
            value={runId}
            onChange={setRunId}
            suggestions={runIds}
            placeholder="run_2024_..."
            className={inputClass + ' w-full'}
            onEnter={run}
          />
        </div>
        <div className="space-y-1">
          <label className="text-[10px] font-mono uppercase tracking-wider text-[var(--color-text-faint)]">
            Vocabulary
          </label>
          <select
            aria-label="Vocabulary"
            value={vocabulary}
            onChange={(e) => setVocabulary(e.target.value)}
            className={inputClass + ' w-full'}
          >
            {VOCAB_OPTIONS.map((v) => (
              <option key={v} value={v}>{v}</option>
            ))}
          </select>
        </div>
      </div>

      <button
        onClick={run}
        disabled={loading || !runId.trim()}
        className={clsx(
          'text-xs font-mono px-4 py-1.5 rounded border transition-colors',
          loading || !runId.trim()
            ? 'border-[var(--color-border)] text-[var(--color-text-faint)] cursor-not-allowed'
            : 'border-[var(--color-accent)] text-[var(--color-accent)] hover:bg-[var(--color-accent)] hover:text-[var(--color-accent-fg)]',
        )}
      >
        {loading ? 'classifying…' : 'Classify'}
      </button>

      <OperationStatus busy={loading} name="Classification" done={result != null} />
      {error && (
        <ErrorBox size="compact" message={error} />
      )}

      <SealStatusNotice source={asked.matches ? seal : null} />
      {result && (
        <ClassifyResultPanel result={result} capsule={capsule} />
      )}
    </section>
  );
}

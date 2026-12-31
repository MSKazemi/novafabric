// Submit one externally computed score to a run (nova score submit) through
// POST /api/runs/{run_id}/scores, which needs the operate scope. Experimental, ADR-0119.
import { useState } from 'react';
import { api, type ScoreSubmission } from '../../../../lib/api';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import { useMutation } from '../../../../lib/useMutation';
import ActionButton from '../../../ui/ActionButton';
import ActionGateNote, { useActionAvailability } from '../../../ui/ActionGateNote';
import { FEATURE_CAPABILITY } from '../../../../lib/featureGate';
import { ErrorBox } from '../../helpers';
import CliEquivalent from '@/components/ui/CliEquivalent';
import { novaCommand, orPlaceholder, placeholder } from '@/lib/shell';

const FIELD = `${FIELD_EDGE} px-2 py-1 text-xs font-mono rounded bg-[var(--color-bg)] text-[var(--color-text)]`;
const LABEL = 'flex flex-col gap-1 text-[10px] text-[var(--color-text-faint)]';

const BLANK = {
  runId: '', name: '', valueType: 'numeric', value: '', source: '', evaluatorId: '',
  subject: '', subjectKind: 'span', evalCard: '', scoreId: '', supersedes: '',
};
type Form = typeof BLANK;

/** The value as the chosen type, or null when the text is not one. */
function typedValue(type: string, text: string): number | boolean | string | null {
  const t = text.trim();
  if (!t) return null;
  if (type === 'numeric') return Number.isFinite(Number(t)) ? Number(t) : null;
  if (type === 'boolean') return t === 'true' ? true : t === 'false' ? false : null;
  return t;
}

/** The request body, or null while a required field is missing. */
function submission(f: Form): ScoreSubmission | null {
  const value = typedValue(f.valueType, f.value);
  const required = [f.runId, f.name, f.source, f.evaluatorId, f.subject, f.evalCard];
  if (value === null || required.some((v) => !v.trim())) return null;
  return {
    name: f.name.trim(),
    value,
    value_type: f.valueType as ScoreSubmission['value_type'],
    source: f.source as ScoreSubmission['source'],
    evaluator_id: f.evaluatorId.trim(),
    subject: f.subject.trim(),
    subject_kind: f.subjectKind as ScoreSubmission['subject_kind'],
    eval_card_digest: f.evalCard.trim(),
    ...(f.scoreId.trim() ? { score_id: f.scoreId.trim() } : {}),
    ...(f.supersedes.trim() ? { supersedes: f.supersedes.trim() } : {}),
  };
}

export default function SubmitScoreForm() {
  const [form, setForm] = useState<Form>(BLANK);
  const gate = useActionAvailability(FEATURE_CAPABILITY.scoreSubmit);
  const submit = useMutation(
    async (runId: string, body: ScoreSubmission) => ({
      runId,
      ...(await api.submitScore(runId, body)),
    }),
    { successMessage: (r) => (r.idempotent_replay ? 'Score was already recorded' : 'Score appended') },
  );
  const body = submission(form);

  const change = (key: keyof Form, value: string) => {
    setForm((f) => ({ ...f, [key]: value, ...(key === 'valueType' ? { value: '' } : {}) }));
    if (!submit.pending) submit.reset();
  };
  const text = (label: string, key: keyof Form, placeholder = '', width = 'w-52') => (
    <label className={LABEL}>
      {label}
      <input
        value={form[key]}
        onChange={(e) => change(key, e.target.value)}
        placeholder={placeholder}
        className={`${FIELD} ${width}`}
      />
    </label>
  );
  const select = (label: string, key: keyof Form, options: string[], unset?: string) => (
    <label className={LABEL}>
      {label}
      <select value={form[key]} onChange={(e) => change(key, e.target.value)} className={`${FIELD} w-36`}>
        {unset && <option value="">{unset}</option>}
        {options.map((o) => <option key={o} value={o}>{o}</option>)}
      </select>
    </label>
  );

  return (
    <section className="space-y-2 rounded border border-[var(--color-border)] p-4">
      <h3 className="text-sm font-semibold text-[var(--color-text)]">
        Submit a score
      </h3>
      <p className="text-[10px] text-[var(--color-text-faint)]">
        Experimental. Appends one externally computed score to a run; it cannot be removed, only
        corrected by a later score that supersedes it. Needs the operate scope.
      </p>
      <div className="flex flex-wrap items-end gap-2">
        {text('Run ID', 'runId', '01JABC…')}
        {text('Metric name', 'name', 'accuracy')}
        {select('Value type', 'valueType', ['numeric', 'boolean', 'categorical'])}
        {form.valueType === 'boolean'
          ? select('Value', 'value', ['true', 'false'], 'Select…')
          : text('Value', 'value', '', 'w-32')}
        {select('Source', 'source', ['human', 'heuristic', 'code', 'judge'], 'Select…')}
        {text('Evaluator ID', 'evaluatorId')}
        {text('Subject digest', 'subject', 'sha256:…', 'w-72')}
        {select('Subject kind', 'subjectKind', ['span', 'capsule'])}
        {text('Eval card digest', 'evalCard', 'sha256:…', 'w-72')}
        {text('Score ID (optional)', 'scoreId', 'ULID, for safe retries')}
        {text('Supersedes (optional)', 'supersedes', 'score_id corrected')}
        <ActionButton
          onClick={() => { if (body) void submit.run(form.runId.trim(), body); }}
          pending={submit.pending}
          disabled={!body || !gate.enabled}
          variant="secondary"
          confirm={{
            title: 'Append this score?',
            body: `It is added to run ${form.runId.trim()} and cannot be removed.`,
            confirmLabel: 'Append score',
          }}
        >
          Submit score
        </ActionButton>
      </div>
      <CliEquivalent command={novaCommand('nova score submit', {
        options: [
          ['--capsule', placeholder('capsule_dir')],
          ['--name', orPlaceholder(form.name, 'name')],
          ['--value', orPlaceholder(form.value, 'value')],
          ['--value-type', form.valueType],
          ['--source', orPlaceholder(form.source, 'source')],
          ['--evaluator', orPlaceholder(form.evaluatorId, 'evaluator_id')],
          ['--subject', orPlaceholder(form.subject, 'sha256:digest')],
          ['--subject-kind', form.subjectKind],
          ['--eval-card', orPlaceholder(form.evalCard, 'sha256:digest')],
          form.scoreId.trim() ? ['--score-id', form.scoreId.trim()] : null,
          form.supersedes.trim() ? ['--supersedes', form.supersedes.trim()] : null,
        ],
      })} />
      <ActionGateNote availability={gate} />
      {submit.error && (
        <ErrorBox size="compact" message={submit.error} />
      )}
      {submit.result && (
        <p className="text-xs text-[var(--color-text-muted)]">
          {submit.result.idempotent_replay
            ? `Already recorded on run ${submit.result.runId}; nothing was added.`
            : `Appended to run ${submit.result.runId}.`}{' '}
          <code className="font-mono">{submit.result.score.score_id}</code>
          {submit.result.config_bound
            ? ' Checked against a score config.'
            : ' No score config applies to this name.'}
        </p>
      )}
    </section>
  );
}

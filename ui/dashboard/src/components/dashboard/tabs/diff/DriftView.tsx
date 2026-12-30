/**
 * Diff → Drift (experimental): did behaviour change between runs, and what changed?
 *
 * The server computes no drift. What it can answer is which drift alerts it has recorded
 * (`GET /api/alerts/recent`); everything else is a `nova drift` line to copy. No record is
 * never shown as "no drift": only a result over its threshold is recorded, and only where an
 * alert endpoint is configured.
 *
 * The address is `?tab=diff&sub=drift`; `run_a` and `run_b` of the comparison fill the form.
 */
import { useId, useState, type ReactNode } from 'react';
import { api, type AlertsRecentResult } from '../../../../lib/api';
import { skippedLines } from '../../triage/alertCounts';
import {
  DIMENSIONS, driftAlerts, lowScoreSteps, pairSteps, periodSteps, type DriftStep,
} from '../../../../lib/driftView';
import { isUnavailable, unavailableProps, useCapabilityState, type GatedFeature } from '../../../../lib/featureGate';
import { useQuery } from '../../../../lib/useQuery';
import { CapabilityPending } from '../../../ui/CapabilityGate';
import CopyButton from '../../../ui/CopyButton';
import EmptyState from '../../../ui/EmptyState';
import FeatureUnavailable from '../../../ui/FeatureUnavailable';
import LoadError from '../../../ui/LoadError';
import PartNotice from '../../../ui/PartNotice';
import Button from '../../../ui/primitives/Button';
import Input from '../../../ui/primitives/Input';
import SegmentedControl from '../../../ui/primitives/SegmentedControl';
import Select from '../../../ui/primitives/Select';
import StatusMark from '../../../ui/primitives/StatusMark';
import RunIdInput from '../../commands/RunIdInput';
import { Loading } from '../../helpers';
import TabShell from '../TabShell';

const GATE: GatedFeature = { capability: 'alerts', feature: 'Recorded drift alerts' };
/** The most the alerts route answers in one read. */
const ALERTS_LIMIT = 200;

type Mode = 'runs' | 'periods' | 'scores';
const MODES = [
  { value: 'runs', label: 'Two runs' },
  { value: 'periods', label: 'Two periods' },
  { value: 'scores', label: 'Low scores' },
] as const;

const FAMILY = { output: 'output drift', behavioral: 'behaviour drift' } as const;

const fromAddress = (key: string) => new URLSearchParams(window.location.search).get(key) ?? '';

function RecordedList({ answer }: { answer: AlertsRecentResult & { truncated?: boolean } }) {
  const found = driftAlerts(answer.alerts);
  const older = answer.truncated === true || answer.total >= ALERTS_LIMIT;
  const skipped = skippedLines(answer);
  const partial = older || skipped > 0;
  return (
    <>
      {found.length > 0 ? (
        <ul aria-label="Recorded drift alerts" className="space-y-2">
          {found.map((alert) => (
            <li key={alert.id} className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
              <span className="inline-flex items-center gap-2 text-sm font-semibold text-[var(--color-text)]">
                <StatusMark tone="pending" />
                Drift recorded
              </span>
              <code className="font-mono text-sm text-[var(--color-text)] [overflow-wrap:anywhere]">{alert.metric}</code>
              <span className="text-xs text-[var(--color-text-muted)]">
                {alert.family && `${FAMILY[alert.family]} · `}<time>{alert.recordedAt}</time> · alert {alert.delivery}
              </span>
            </li>
          ))}
        </ul>
      ) : (
        <EmptyState
          variant="inline"
          className="!p-0 !text-left"
          message={answer.alerting_configured
            ? (older
              ? 'No drift alert among the newest alerts.'
              : partial ? 'No drift alert among the alerts that were read.' : 'No drift alert is recorded.')
            : 'This server has no alert endpoint, so no drift alert may have been recorded.'}
        />
      )}
      {older && (
        <PartNotice testId="drift-part" shown="Older alerts were not read.">There may be more.</PartNotice>
      )}
      {skipped > 0 && (
        <PartNotice testId="drift-skipped" shown="Partial:">
          {skipped === 1 ? '1 line' : `${skipped} lines`} of the alert logs could not be read, so a drift alert may be
          missing.
        </PartNotice>
      )}
    </>
  );
}

function Recorded() {
  const capability = useCapabilityState(GATE.capability);
  const reads = !isUnavailable(capability) && capability.state !== 'pending';
  const query = useQuery(
    () => (reads ? api.alertsRecent(ALERTS_LIMIT) : Promise.resolve(null)),
    [reads],
  );
  const heading = useId();
  return (
    <section
      aria-labelledby={heading}
      data-testid="drift-recorded"
      className="rounded-lg border border-[var(--color-border-strong)] bg-[var(--color-bg-raised)] p-4 space-y-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 id={heading} className="text-sm font-semibold text-[var(--color-text)]">Recorded drift alerts</h3>
        {reads && <Button size="sm" variant="ghost" onClick={query.reload}>Check again</Button>}
      </div>
      {isUnavailable(capability) ? (
        <FeatureUnavailable {...unavailableProps(GATE, capability)} />
      ) : capability.state === 'pending' ? (
        <CapabilityPending />
      ) : (
        <>
          {query.loading && !query.data && <Loading />}
          {query.error && (
            <LoadError what="the recorded drift alerts" error={query.error} stale={query.data !== null} onRetry={query.reload} />
          )}
          {query.data && <RecordedList answer={query.data} />}
        </>
      )}
      <p className="max-w-prose text-xs text-[var(--color-text-muted)]">
        An alert holds the metric and the time, not the size of the change or the runs. Only{' '}
        <code className="font-mono">nova drift detect</code> records one, when its result is over the threshold
        and an alert endpoint (<code className="font-mono">NOVA_ALERTS_*</code>) is set where it runs. An empty
        list does not mean that nothing drifted.
      </p>
    </section>
  );
}

function Labelled({ label, hint, children }: { label: string; hint?: string; children: (id: string) => ReactNode }) {
  const id = useId();
  return (
    <div className="min-w-0 space-y-1">
      <label htmlFor={id} className="block text-xs font-medium text-[var(--color-text)]">{label}</label>
      {children(id)}
      {hint && <p className="text-2xs text-[var(--color-text-muted)]">{hint}</p>}
    </div>
  );
}

function TextField({ label, value, onChange, hint, placeholder }: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  hint?: string;
  placeholder?: string;
}) {
  return (
    <Labelled label={label} hint={hint}>
      {(id) => (
        <Input id={id} value={value} placeholder={placeholder} className="font-mono" onChange={(e) => onChange(e.target.value)} />
      )}
    </Labelled>
  );
}

function Step({ number, title, note, steps }: { number?: number; title: string; note?: string; steps: DriftStep[] }) {
  return (
    <div className="space-y-2">
      <h3 className="text-sm font-semibold text-[var(--color-text)]">
        {number !== undefined && <span aria-hidden="true" className="mr-2 font-mono text-[var(--color-text-faint)]">{number}</span>}
        {title}
      </h3>
      {note && <p className="max-w-prose text-xs text-[var(--color-text-muted)]">{note}</p>}
      <ul className="space-y-2">
        {steps.map((step) => (
          <li key={step.line} className="space-y-1">
            <div className="flex flex-wrap items-start gap-2">
              <code className="min-w-0 rounded border border-[var(--color-border)] bg-[var(--color-bg-sunken)] px-2 py-1 font-mono text-xs text-[var(--color-text)] [overflow-wrap:anywhere]">
                {step.line}
              </code>
              {step.missing.length === 0 && <CopyButton text={step.line} />}
            </div>
            {step.missing.length > 0 && (
              <p className="text-xs text-[var(--color-text-muted)]">To copy, fill in: {step.missing.join(', ')}.</p>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}

const CAPSULES_HINT = 'On the machine where you run the lines.';
const PERIOD_HINT = 'An age such as 7d, or a time such as 2026-07-01T00:00:00Z.';

function Measure() {
  const [mode, setMode] = useState<Mode>('runs');
  const [baseline, setBaseline] = useState(() => fromAddress('run_a'));
  const [candidate, setCandidate] = useState(() => fromAddress('run_b'));
  const [capsules, setCapsules] = useState('');
  // Each comparison measures something else, so each has its own threshold.
  const [distance, setDistance] = useState('');
  const [shift, setShift] = useState('');
  const [quality, setQuality] = useState('');
  const [dimension, setDimension] = useState<string>(DIMENSIONS[0]);
  const [score, setScore] = useState('');
  const [statistic, setStatistic] = useState<'psi' | 'ks'>('psi');
  const [baselineSince, setBaselineSince] = useState('');
  const [baselineUntil, setBaselineUntil] = useState('');
  const [since, setSince] = useState('');
  const [until, setUntil] = useState('');

  const directory = <TextField label="Capsule directory" value={capsules} onChange={setCapsules} hint={CAPSULES_HINT} />;
  const pair = pairSteps({ baseline, candidate, capsules, threshold: distance });

  return (
    <div className="space-y-4">
      <p className="max-w-prose text-xs text-[var(--color-text-muted)]">
        This server does not compute drift. Run these lines on a machine that holds the capsules; running them
        from the console is not decided yet.
      </p>
      <SegmentedControl radio aria-label="What to compare" segments={MODES} value={mode} onChange={setMode} />

      {mode === 'runs' && (
        <>
          <div className="grid gap-3 sm:grid-cols-2">
            <Labelled label="Baseline run">{(id) => <RunIdInput id={id} value={baseline} onChange={setBaseline} />}</Labelled>
            <Labelled label="Candidate run">{(id) => <RunIdInput id={id} value={candidate} onChange={setCandidate} />}</Labelled>
            {directory}
            <TextField label="Threshold" value={distance} onChange={setDistance} hint="The distance from which you call it a change. There is no default." />
          </div>
          <Step number={1} title="Measure drift" note="The first line writes a file and the second reads it." steps={pair.measure} />
          <Step number={2} title="Find the cause" note="What changed between the inputs of the two runs. It is a correlation, not a proven cause." steps={pair.cause} />
        </>
      )}

      {mode === 'periods' && (
        <>
          <div className="grid gap-3 sm:grid-cols-2">
            <Labelled label="Metric">
              {(id) => (
                <Select id={id} value={dimension} onChange={(e) => setDimension(e.target.value)}>
                  {DIMENSIONS.map((d) => <option key={d} value={d}>{d}</option>)}
                  <option value="score">eval score</option>
                </Select>
              )}
            </Labelled>
            {dimension === 'score'
              ? <TextField label="Score name" value={score} onChange={setScore} />
              : <div aria-hidden="true" className="hidden sm:block" />}
            <TextField label="Baseline from" value={baselineSince} onChange={setBaselineSince} placeholder="30d" hint={PERIOD_HINT} />
            <TextField label="Baseline to" value={baselineUntil} onChange={setBaselineUntil} placeholder="7d" />
            <TextField label="Later from" value={since} onChange={setSince} placeholder="7d" />
            <TextField label="Later to" value={until} onChange={setUntil} hint="Empty means up to now." />
            <Labelled label="Statistic">
              {(id) => (
                <Select id={id} value={statistic} onChange={(e) => setStatistic(e.target.value === 'ks' ? 'ks' : 'psi')}>
                  <option value="psi">psi</option>
                  <option value="ks">ks</option>
                </Select>
              )}
            </Labelled>
            <TextField label="Threshold" value={shift} onChange={setShift} hint="There is no default." />
            {directory}
          </div>
          <Step
            title="Measure drift"
            note="The first line writes a file and the second reads it."
            steps={periodSteps({ dimension, score, statistic, baselineSince, baselineUntil, since, until, threshold: shift, capsules })}
          />
        </>
      )}

      {mode === 'scores' && (
        <>
          <div className="grid gap-3 sm:grid-cols-2">
            <TextField label="Score name" value={score} onChange={setScore} />
            <TextField label="Threshold" value={quality} onChange={setQuality} hint="A successful run with a score below this is listed." />
            <TextField label="From" value={since} onChange={setSince} hint={PERIOD_HINT} />
            <TextField label="To" value={until} onChange={setUntil} hint="Both empty means every run." />
            {directory}
          </div>
          <Step
            title="Find low scores"
            note="Runs that reported success with a low score. It is a list to review, not a verdict."
            steps={lowScoreSteps({ metric: score, threshold: quality, since, until, capsules })}
          />
        </>
      )}
    </div>
  );
}

export default function DriftView({ onBack }: { onBack?: () => void }) {
  return (
    <TabShell
      title="Drift"
      icon="diff"
      subtitle="Did behaviour change between runs, and what changed? Experimental."
      cli={['nova drift collect', 'nova drift detect', 'nova drift fingerprint', 'nova drift root-cause', 'nova drift silent-failure']}
      actions={onBack && <Button size="sm" variant="ghost" onClick={onBack}>Back to Diff</Button>}
    >
      <div className="space-y-6">
        <Recorded />
        <Measure />
      </div>
    </TabShell>
  );
}

// Storage → Retention (experimental): what `nova retention status`, `plan` and `explain` print,
// asked of the server. The section removes nothing: `apply` destroys data and stays a command.
// It shows the server's answers and their warnings, and nothing for an answer it cannot read.
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { useCapabilityState } from '../../../../lib/featureGate';
import { FIELD_EDGE } from '../../../../lib/fieldClass';
import { novaCommand, orPlaceholder } from '../../../../lib/shell';
import { HIDDEN_SECRET, holdsSecret, shownText } from '../../../../lib/shownText';
import { RecordTable } from '../../../evidence/recordParts';
import ActionButton from '../../../ui/ActionButton';
import { CapabilityPending } from '../../../ui/CapabilityGate';
import EmptyState from '../../../ui/EmptyState';
import FeatureUnavailable from '../../../ui/FeatureUnavailable';
import LoadError from '../../../ui/LoadError';
import PartNotice from '../../../ui/PartNotice';
import { SkeletonRows } from '../../../ui/Skeleton';
import ConsoleReadError, { type FailedRead } from '../../commands/ConsoleReadError';
import { runConsoleRead } from '../../commands/consoleRead';
import { CliRefRow } from '../admin/helpers';

export const NOTHING_REMOVED = 'This page removes nothing. It shows what applying a retention policy would do.';
const UNREADABLE = 'The answer of the server cannot be read by this page, so nothing is shown.';

type Obj = Record<string, unknown>;
const isObj = (v: unknown): v is Obj => typeof v === 'object' && v !== null && !Array.isArray(v);
const objs = (v: unknown): v is Obj[] => Array.isArray(v) && v.every(isObj);
const texts = (v: unknown): v is string[] => Array.isArray(v) && v.every((x) => typeof x === 'string');
const text = (v: unknown) => (typeof v === 'string' && v ? shownText(v) : '-');
const num = (v: unknown) => (typeof v === 'number' ? v.toLocaleString('en-US') : '-');
const counted = (n: number, one: string) => `${n.toLocaleString('en-US')} ${one}${n === 1 ? '' : 's'}`;
/** A sentence of the server, whole: a cut one can lose the setting it says to add. */
const whole = (v: string) => (holdsSecret(v) ? HIDDEN_SECRET : v);

interface Unknown { capsules: string[]; keys: number }
interface Preview {
  bindings: Obj[]; due: Obj[]; held: Obj[]; unknown: Unknown; notice: string | null;
  /** Configured stores a purge would not clear. */
  notErased: string[]; truncated: boolean; warnings: string[];
}
interface Explanation {
  matched: Obj[]; holds: string[]; bindingHolds: Obj[]; unknownHolds: Obj[]; lockedUntil: string | null; acted: boolean;
  createdAt: unknown; warnings: string[]; truncated: boolean;
}
type Failed = FailedRead | { state: 'unreadable' };
type Shown<T> = { kind: 'idle' } | { kind: 'running' } | { kind: 'ok'; value: T } | { kind: 'failed'; why: Failed };

function unknownOf(v: unknown): Unknown | null {
  if (!isObj(v) || !texts(v.unreadable_capsules) || !texts(v.redaction_manifest_unreadable)) return null;
  return {
    capsules: [...new Set([...v.unreadable_capsules, ...v.redaction_manifest_unreadable])],
    keys: typeof v.unreadable_keys === 'number' ? v.unreadable_keys : 0,
  };
}

/** A read that was refused, failed or cannot be read: never an empty answer. */
function Failure({ why, what, onRetry }: { why: Failed; what: string; onRetry: () => void }) {
  if (why.state === 'unreadable') return <LoadError what={what} error={UNREADABLE} onRetry={onRetry} variant="bordered" />;
  return <ConsoleReadError outcome={why} what={what} onRetry={onRetry} />;
}

function Warnings({ list }: { list: string[] }) {
  if (!list.length) return null;
  return (
    <ul aria-label="Warnings of the server" className="space-y-1">
      {list.map((w) => (
        <li key={w} className="flex items-start gap-2 text-xs text-[var(--color-text)]">
          <span aria-hidden="true" className="text-[var(--color-status-pending)]">⚠</span>
          <span className="[overflow-wrap:anywhere]">{whole(w)}</span>
        </li>
      ))}
    </ul>
  );
}

const note = (children: ReactNode) => <p className="text-[11px] text-[var(--color-text-muted)] max-w-prose">{children}</p>;

/** The registry option of both command lines: a visible gap until one is named. */
const named = (registry: string) => ({ options: [['--registry', orPlaceholder(registry, 'registry')] as const] });
const planLine = (registry: string) => novaCommand('nova retention plan', named(registry));
const applyLine = (registry: string) => novaCommand('nova retention apply', named(registry));

/** The line under a result. It is mounted before there is one, so that a reader hears it arrive. */
function Verdict({ testId, children }: { testId?: string; children: ReactNode }) {
  return (
    <p role="status" data-testid={testId} className="text-sm font-medium text-[var(--color-text)] empty:sr-only">
      {children}
    </p>
  );
}

function previewVerdict({ due, held, unknown, truncated }: Preview): string {
  const unread = unknown.capsules.length > 0 || unknown.keys > 0;
  // A capsule that could not be read is not judged, so more may be due than is listed.
  const least = truncated || unknown.capsules.length > 0 ? 'at least ' : '';
  const back = held.length ? ` · ${least}${held.length.toLocaleString('en-US')} held back` : '';
  if (due.length) return `Apply would act on ${least}${counted(due.length, 'capsule')}${back}`;
  // Neither a list cut to nothing nor an unread capsule is "none".
  if (truncated) return `The server cut the list, so capsules are not counted here${back}`;
  if (unread) return `No capsule is shown as due, but not everything could be read${back}`;
  return `Apply would act on no capsule${back}`;
}

function PreviewResult({ value }: { value: Preview }) {
  const { bindings, due, held, unknown, notice, notErased, truncated, warnings } = value;
  const least = truncated ? 'at least ' : '';
  return (
    <>
      <Warnings list={warnings} />
      {notErased.length > 0 && (
        <Warnings list={[`A purge would not erase everything: ${notErased.join(', ')} would keep its copy.`]} />
      )}
      {(unknown.capsules.length > 0 || unknown.keys > 0) && (
        <PartNotice testId="retention-unknown" shown="Not everything could be read.">
          {unknown.capsules.length > 0 && `The data subjects of ${least}${counted(unknown.capsules.length, 'capsule')} are not known.`}
          {unknown.keys > 0 && ` ${counted(unknown.keys, 'key')} of the key store cannot be read.`}
          {unknown.capsules.length > 0 && (
            <span className="mt-1 block font-mono text-[11px] [overflow-wrap:anywhere]">{unknown.capsules.map(shownText).join(', ')}</span>
          )}
        </PartNotice>
      )}
      {truncated && (
        <PartNotice testId="retention-part" shown="The server cut this list.">
          Not every row is here. Run the command below for all of them.
        </PartNotice>
      )}
      {bindings.length === 0 ? (
        !truncated && <EmptyState variant="inline" message="This registry has no enabled retention binding." />
      ) : (
        <RecordTable
          named
          atLeast={truncated}
          title="Retention bindings"
          columns={['Binding', 'Action', 'Due now', 'Apply would skip', 'Held or in error', 'Capture runs left out', 'Next due']}
          rows={bindings.map((b) => [
            <span key="b" className="font-mono">{text(b.binding_id)}</span>,
            text(b.action), num(b.due_now), num(b.due_now_refused), num(b.held), num(b.excluded_capture_capsules), text(b.next_due_at),
          ])}
          total={bindings.length}
          defects={[]}
          empty="No binding."
        />
      )}
      {due.length + held.length > 0 && (
        <RecordTable
          named
          atLeast={truncated}
          title="Plan (dry run)"
          columns={['Capsule', 'Action', 'What apply would do', 'Why', 'Binding']}
          rows={[...held, ...due].map((r) => [
            <span key="c" className="font-mono">{text(r.item_id)}</span>,
            text(r.action),
            r.outcome === 'dry-run' ? 'would act' : text(r.outcome),
            <span key="w">{typeof r.reason === 'string' && r.reason ? whole(r.reason) : '-'}{typeof r.worm_locked_until === 'string' && ` until ${shownText(r.worm_locked_until)}`}</span>,
            <span key="b" className="font-mono">{text(r.binding_id)}</span>,
          ])}
          total={due.length + held.length}
          defects={[]}
          empty="No capsule is due."
        />
      )}
      {notice && note(whole(notice))}
    </>
  );
}

function explainVerdict({ matched, truncated }: Explanation): string {
  if (!matched.length) return truncated ? 'The server cut the list of matching bindings.' : 'No enabled binding matches this capsule.';
  const least = truncated ? 'at least ' : '';
  const dueNow = matched.filter((m) => m.due_now === true).length;
  return `Matched by ${least}${counted(matched.length, 'binding')}, ${least}${dueNow} due now`;
}

/** What apply does with this capsule, said only as far as the answer carries it. */
function applySentence({ acted, holds, bindingHolds, unknownHolds, lockedUntil }: Explanation): string {
  const see = 'The dry run says what apply would do with it.';
  if (!acted) return 'Apply does not act on this capsule under the options of this registry.';
  if (holds.length || bindingHolds.length) return `A legal hold covers this capsule. ${see}`;
  if (lockedUntil) return `A storage lock keeps this capsule until ${shownText(lockedUntil)}. ${see}`;
  if (unknownHolds.length) return `Whether a retention binding holds this capsule is not known. ${see}`;
  return 'Apply includes this capsule in its sweep. No legal hold or storage lock is listed for it.';
}

/** `registry/binding`, or what is left of the two. The server writes `*` for a location, which names no registry. */
function bindingName({ registry, binding_id: id }: Obj): string {
  const where = registry === '*' ? 'a hold location' : text(registry);
  return typeof id === 'string' ? `${where}/${shownText(id)}` : where;
}

function bindingHoldsText({ bindingHolds, unknownHolds }: Explanation): string {
  const listed = bindingHolds.map(bindingName);
  const unread = unknownHolds.map((b) => `unknown (${bindingName(b)}: ${text(b.reason)})`);
  return [...listed, ...unread].join(', ') || 'none listed';
}

function ExplanationResult({ value }: { value: Explanation }) {
  const { matched, holds, lockedUntil, createdAt, warnings, truncated } = value;
  return (
    <>
      <Warnings list={warnings} />
      {truncated && (
        <PartNotice testId="retention-explain-part" shown="The server cut this list.">
          Not every matching binding is here.
        </PartNotice>
      )}
      <ul className="text-xs text-[var(--color-text)] space-y-0.5 [overflow-wrap:anywhere]">
        <li>Active registry legal holds: {holds.length ? <span className="font-mono">{holds.map(shownText).join(', ')}</span> : 'none listed'}</li>
        <li>Binding legal holds: {bindingHoldsText(value)}</li>
        <li>Storage lock: {lockedUntil ? `until ${shownText(lockedUntil)}` : 'none listed'}</li>
        <li>{applySentence(value)}</li>
        <li>Created: {text(createdAt)}</li>
      </ul>
      {matched.length > 0 && (
        <RecordTable
          named
          atLeast={truncated}
          title="Bindings that match"
          columns={['Binding', 'Action', 'Due at', 'Due now']}
          rows={matched.map((m) => [
            <span key="b" className="font-mono">{text(m.binding_id)}</span>,
            text(m.action), text(m.due_at), m.due_now === true ? 'yes' : 'no',
          ])}
          total={matched.length}
          defects={[]}
          empty="None."
        />
      )}
    </>
  );
}

export default function RetentionSection() {
  const served = useCapabilityState('console_read_retention_status');
  const [registry, setRegistry] = useState('');
  const [capsule, setCapsule] = useState('');
  const [preview, setPreview] = useState<Shown<Preview>>({ kind: 'idle' });
  const [explained, setExplained] = useState<Shown<Explanation>>({ kind: 'idle' });
  const running = useRef<{ preview?: AbortController; explain?: AbortController }>({});
  useEffect(() => () => { running.current.preview?.abort(); running.current.explain?.abort(); }, []);

  const name = registry.trim();

  const start = (kind: 'preview' | 'explain') => {
    running.current[kind]?.abort();
    const controller = new AbortController();
    running.current[kind] = controller;
    return controller.signal;
  };

  const loadPreview = async () => {
    const signal = start('preview');
    setPreview({ kind: 'running' });
    const fail = (why: Failed) => setPreview({ kind: 'failed', why });
    const status = await runConsoleRead('retention-status', { registry: name }, signal);
    if (signal.aborted || status.state === 'cancelled') return;
    if (status.state !== 'done') return fail(status);
    const plan = await runConsoleRead('retention-plan', { registry: name }, signal);
    if (signal.aborted || plan.state === 'cancelled') return;
    if (plan.state !== 'done') return fail(plan);
    const s = status.answer.result;
    const p = plan.answer.result;
    const unknown = isObj(p) ? unknownOf(p.unknown_subjects) : null;
    if (!isObj(s) || !objs(s.bindings) || !isObj(p) || !objs(p.due) || !objs(p.held) || !unknown) {
      return fail({ state: 'unreadable' });
    }
    const capture = isObj(p.capture_capsules) ? p.capture_capsules : {};
    setPreview({
      kind: 'ok',
      value: {
        bindings: s.bindings, due: p.due, held: p.held, unknown,
        notice: typeof capture.notice === 'string' ? capture.notice : null,
        notErased: texts(p.not_erased) ? p.not_erased : [],
        truncated: status.answer.truncated || plan.answer.truncated,
        warnings: [...new Set([...status.answer.warnings, ...plan.answer.warnings])],
      },
    });
  };

  const explain = async () => {
    const signal = start('explain');
    setExplained({ kind: 'running' });
    const read = await runConsoleRead('retention-explain', { registry: name, capsule_id: capsule.trim() }, signal);
    if (signal.aborted || read.state === 'cancelled') return;
    if (read.state !== 'done') return setExplained({ kind: 'failed', why: read });
    const r = read.answer.result;
    // A missing list of holds is not "no hold".
    if (!isObj(r) || !objs(r.matched_bindings) || !texts(r.active_legal_holds) || !objs(r.binding_holds)
      || !objs(r.binding_holds_unknown) || typeof r.swept_by_apply !== 'boolean') {
      return setExplained({ kind: 'failed', why: { state: 'unreadable' } });
    }
    setExplained({
      kind: 'ok',
      value: {
        matched: r.matched_bindings, holds: r.active_legal_holds, acted: r.swept_by_apply, createdAt: r.created_at,
        bindingHolds: r.binding_holds, unknownHolds: r.binding_holds_unknown,
        lockedUntil: typeof r.worm_locked_until === 'string' ? r.worm_locked_until : null,
        warnings: read.answer.warnings, truncated: read.answer.truncated,
      },
    });
  };

  const field = `${FIELD_EDGE} w-56 max-w-full px-2 py-1 text-xs font-mono rounded bg-[var(--color-bg)] text-[var(--color-text)]`;
  const label = 'flex flex-col gap-1 text-[11px] text-[var(--color-text-muted)]';
  // Until the server has said that it serves the reads, there is nothing to press.
  const notServed = served.state !== 'available' && served.state !== 'pending';
  const notServedReason = served.state === 'unknown'
    ? 'the server has not said what it serves'
    : served.state === 'not-enabled'
      ? 'this server was started without the console read operations'
      : 'this server does not serve the retention reads';

  return (
    <section aria-labelledby="retention-title" className="space-y-3">
      <div>
        <h3 id="retention-title" className="text-xs font-semibold text-[var(--color-text-muted)] uppercase tracking-wider">
          Retention (experimental)
        </h3>
        <p className="text-sm text-[var(--color-text)]">{NOTHING_REMOVED}</p>
      </div>

      {notServed && (
        <FeatureUnavailable
          feature="Retention preview"
          reason={notServedReason}
          enable="nova serve --experimental --console-read"
          cli={planLine(name)}
        />
      )}
      {served.state === 'pending' && <CapabilityPending />}

      {served.state === 'available' && (
        <>
          <form
            className="flex flex-wrap items-end gap-2"
            onSubmit={(e) => { e.preventDefault(); if (name) void loadPreview(); }}
          >
            <label className={label}>
              Registry
              <input
                name="retention-registry"
                value={registry}
                onChange={(e) => {
                  setRegistry(e.target.value);
                  // An answer for another name must not stay under this one.
                  running.current.preview?.abort();
                  running.current.explain?.abort();
                  setPreview({ kind: 'idle' });
                  setExplained({ kind: 'idle' });
                }}
                autoComplete="off"
                className={field}
              />
            </label>
            <ActionButton
              variant="primary"
              size="sm"
              onClick={() => void loadPreview()}
              disabled={!name}
              pending={preview.kind === 'running'}
            >
              Preview retention
            </ActionButton>
          </form>
          {preview.kind === 'running' && <SkeletonRows rows={2} />}
          {preview.kind === 'failed' && <Failure why={preview.why} what="the retention preview" onRetry={() => void loadPreview()} />}
          <Verdict testId="retention-verdict">{preview.kind === 'ok' && previewVerdict(preview.value)}</Verdict>
          {preview.kind === 'ok' && <PreviewResult value={preview.value} />}

          <form
            className="flex flex-wrap items-end gap-2 border-t border-[var(--color-border)] pt-3"
            onSubmit={(e) => { e.preventDefault(); if (name && capsule.trim()) void explain(); }}
          >
            <label className={label}>
              Capsule id
              <input
                name="retention-capsule"
                value={capsule}
                onChange={(e) => {
                  setCapsule(e.target.value);
                  running.current.explain?.abort();
                  setExplained({ kind: 'idle' });
                }}
                autoComplete="off"
                className={field}
              />
            </label>
            <ActionButton
              size="sm"
              onClick={() => void explain()}
              disabled={!name || !capsule.trim()}
              pending={explained.kind === 'running'}
            >
              Explain
            </ActionButton>
          </form>
          {explained.kind === 'running' && <SkeletonRows rows={2} />}
          {explained.kind === 'failed' && <Failure why={explained.why} what="the retention explanation" onRetry={() => void explain()} />}
          <div data-testid={explained.kind === 'ok' ? 'retention-explanation' : undefined} className="space-y-2">
            <Verdict>{explained.kind === 'ok' && explainVerdict(explained.value)}</Verdict>
            {explained.kind === 'ok' && <ExplanationResult value={explained.value} />}
          </div>
        </>
      )}

      <div className="space-y-1.5">
        {!notServed && <CliRefRow cmd={planLine(name)} label="The same preview in a terminal" />}
        <CliRefRow cmd={applyLine(name)} label="Apply: run on the server host" />
        {note('apply destroys data, so the console shows the command and does not run it.')}
      </div>
    </section>
  );
}

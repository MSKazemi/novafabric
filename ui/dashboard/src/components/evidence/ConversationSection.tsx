// The conversation section of "Records of a run" (nova consent show / hitl context show / hitl
// handoff list). Experimental. These records are about people. The tables show stored values: no
// digest, signature, turn or run binding is checked and no time is compared. The one check is
// ConsentCheck, which the server runs when a person asks for it.
import { useState } from 'react';
import {
  SHOWN_LIMIT, type Consent, type ConversationView, type Decision, type Handoff,
} from '../../lib/conversationRecords';
import type { Held } from '../../lib/embodied';
import { FIELD_EDGE } from '../../lib/fieldClass';
import type { Records } from '../../lib/frontierSafety';
import { holdsAddress } from '../../lib/shownText';
import { novaCommand, orPlaceholder, pathWord, placeholder, type CommandOption } from '../../lib/shell';
import EmptyState from '../ui/EmptyState';
import ConsentCheck from './ConsentCheck';
import { CommandLine, Faint, Heading, Mono, RecordTable, Short, Summary, Unfit, count, digest, malformed, note, plural } from './recordParts';

// What the `nova consent` and `nova hitl` commands print, word for word.
export const CONSENT_NOTICE = 'Record-only: NovaFabric records this consent receipt and re-checks its digest. It does not assert that the consent was freely given, informed, specific, lawful, or otherwise legally valid (ADR-0150 D3/D7).';
export const HITL_NOTICE = 'Record-only: NovaFabric records what was shown, decided, overridden, surfaced, handed off and acted under. It does not adjudicate the decision, grant or deny any right, or certify that human oversight was adequate or lawful (ADR-0150 D7).';
export const NO_CONSENTS = 'Consent receipts: 0';
export const NO_HANDOFFS = 'Handoffs: 0';
const noReceipt = (turn: string) => `No decision-context receipt for turn ${turn}.`;

type Command = 'consent show' | 'context show' | 'handoff list' | 'consent verify' | 'context verify' | 'consent verify-attestation'
  | 'consent record' | 'consent withdraw' | 'consent attest';

/** The command for the same records. record, withdraw and attest write; the others only read. */
export function conversationCommand(command: Command, capsulePath: string | null | undefined, turn = ''): string {
  const capsule: CommandOption = ['--capsule', pathWord(capsulePath)];
  switch (command) {
    case 'consent show':
      return novaCommand('nova consent show', { options: [capsule] });
    case 'context show':
      return novaCommand('nova hitl context show', { options: [capsule, ['--turn', orPlaceholder(turn, 'turn')]] });
    case 'handoff list':
      return novaCommand('nova hitl handoff list', { options: [capsule] });
    case 'consent verify':
      return novaCommand('nova consent verify', { options: [capsule] });
    case 'context verify':
      return novaCommand('nova hitl context verify', { options: [capsule] });
    case 'consent verify-attestation':
      return novaCommand('nova consent verify-attestation', {
        options: [capsule, ['--attestation', placeholder('attestation')], ['--public-key', placeholder('public_key')]],
      });
    case 'consent record':
      return novaCommand('nova consent record', {
        options: [capsule, ['--subject', placeholder('subject')], ['--purpose', placeholder('purpose')], ['--scope', placeholder('scope')]],
      });
    case 'consent withdraw':
      return novaCommand('nova consent withdraw', { options: [capsule, ['--consent-id', placeholder('consent_id')]] });
    case 'consent attest':
      return novaCommand('nova consent attest', { options: [capsule, ['--key', placeholder('key')]] });
  }
}

const command = (name: Command, path: string | null, turn?: string) => (
  <CommandLine testId={`conversation-command-${name.replace(' ', '-')}`} text={conversationCommand(name, path, turn)} />
);

const mono = (value: string) => <span className="font-mono">{value}</span>;
/** A reason is a code, shown whole, or the digest of a longer text, cut as a digest is. */
const reasonText = (value: string) => (value.startsWith('sha256:') ? <Short value={value} /> : value);

function Consents({ list, runId, path }: { list: Held<Records<Consent>>; runId: string; path: string | null }) {
  const title = 'Consent receipts';
  // A list the page cannot draw gets the check too: the server reads the record itself.
  const check = (list === 'unfit' || !!list?.total) && <ConsentCheck runId={runId} />;
  if (list === 'unfit') {
    return (
      <Unfit title={title} what="list of consent receipts">
        {command('consent show', path)}
        {check}
        {command('consent verify', path)}
      </Unfit>
    );
  }
  return (
    <div className="space-y-1.5">
      <RecordTable
        named
        title={title}
        columns={['Receipt', 'Data subject', 'Purpose and processing', 'Given and expiry', 'Withdrawal']}
        rows={(list?.rows ?? []).map((c) => [
          <span key="r">
            <Mono>[{c.index}] {c.id}</Mono>
            <Faint>{digest(c.digest, '')}</Faint>
            {c.turn && <Faint>turn {c.turn}</Faint>}
          </span>,
          mono(c.subject),
          <span key="p">{c.purpose}<Faint>{c.actions.join(', ')}</Faint></span>,
          <span key="g">{c.givenAt}<Faint>expiry {c.expiry ?? '-'}</Faint></span>,
          <span key="w">
            {c.withdrawnAt ? `withdrawn at ${c.withdrawnAt}` : 'not withdrawn'}
            <Faint>withdrawable: {String(c.withdrawable)}</Faint>
          </span>,
        ])}
        total={list?.total ?? 0}
        defects={list?.defects ?? []}
        empty={list?.total ? 'No entry can be shown.' : NO_CONSENTS}
      />
      {note(CONSENT_NOTICE)}
      {note('Neither this page nor the command says whether a consent is in force today.')}
      {command('consent show', path)}
      {check}
      {command('consent verify', path)}
    </div>
  );
}

function Decisions({ list, path }: { list: Held<Records<Decision>>; path: string | null }) {
  const [turn, setTurn] = useState('');
  const title = 'Decision-context receipts';
  if (list === 'unfit') return <Unfit title={title} what="list of decision-context receipts">{command('context show', path)}</Unfit>;
  const all = list?.rows ?? [];
  const chosen = turn.trim();
  const rows = chosen ? all.filter((d) => d.turnRef === chosen) : all;
  return (
    <div className="space-y-1.5">
      <p role="status" className="text-[11px] text-[var(--color-text-muted)] empty:sr-only">
        {chosen && list ? `decision-context receipts: ${count(list.total)} recorded, ${count(rows.length)} shown` : ''}
      </p>
      <RecordTable
        named
        title={title}
        filter={(
          <label className="flex flex-col gap-1 text-[10px] text-[var(--color-text-faint)]">
            Deciding turn
            <input
              name="conversation-turn-filter"
              list="conversation-turns"
              value={turn}
              onChange={(e) => setTurn(e.target.value)}
              autoComplete="off"
              className={`${FIELD_EDGE} w-56 max-w-full px-2 py-1 text-xs font-mono rounded bg-[var(--color-bg)] text-[var(--color-text)]`}
            />
            <datalist id="conversation-turns">
              {[...new Set(all.map((d) => d.turnRef))].filter((t) => !holdsAddress(t)).map((t) => <option key={t} value={t} />)}
            </datalist>
          </label>
        )}
        columns={['Turn', 'Decision and reason', 'Decided by', 'Shown to the person', 'Context root']}
        rows={rows.map((d) => [
          <Mono key="t">[{d.index}] {d.turn}</Mono>,
          <span key="d">
            {d.decision}
            <Faint>{reasonText(d.reason)}</Faint>
            {d.decidedAt && <Faint>{d.decidedAt}</Faint>}
          </span>,
          mono(d.decidedBy),
          <span key="s">
            {d.items.map((item, i) => (
              <span key={i} className="block">[{i}] {item.kind} {digest(item.digest, '')} {item.renderedAt}</span>
            ))}
            {d.itemCount > SHOWN_LIMIT && <Faint>and {count(d.itemCount - SHOWN_LIMIT)} more shown items</Faint>}
          </span>,
          <span key="c">{digest(d.root, '')}{d.approval && <Faint>approval {digest(d.approval, '')}</Faint>}</span>,
        ])}
        total={chosen ? rows.length : list?.total ?? 0}
        defects={list?.defects ?? []}
        empty={chosen ? noReceipt(chosen)
          : list?.total ? 'No entry can be shown.' : 'This run stored no decision-context receipt.'}
      />
      {note('The command also re-checks each receipt: the turn, the context root against the shown items, the times and who decided. This page checks none of that.')}
      {command('context show', path, chosen)}
    </div>
  );
}

function Handoffs({ list, path }: { list: Held<Records<Handoff>>; path: string | null }) {
  const title = 'Accountability handoffs';
  if (list === 'unfit') return <Unfit title={title} what="list of handoffs">{command('handoff list', path)}</Unfit>;
  return (
    <div className="space-y-1.5">
      <RecordTable
        named
        title={title}
        columns={['Turn and time', 'From', 'To', 'Scope and reason', 'Stored signature']}
        rows={(list?.rows ?? []).map((h) => [
          <span key="t"><Mono>[{h.index}] {h.turn}</Mono><Faint>{h.at}</Faint></span>,
          mono(h.from),
          mono(h.to),
          <span key="s">{h.scope.join(', ')}<Faint>{reasonText(h.reason)}</Faint></span>,
          <span key="g">
            {digest(h.signature, '')}
            {h.signer && <Faint>signer {h.signer}</Faint>}
            {h.signerKey && <Faint>key {digest(h.signerKey, '')}</Faint>}
            {h.runId && <Faint>run {h.runId}</Faint>}
          </span>,
        ])}
        total={list?.total ?? 0}
        defects={list?.defects ?? []}
        empty={list?.total ? 'No entry can be shown.' : NO_HANDOFFS}
      />
      {note('The command also checks each signature, the key against the signer, the run that the handoff names and the turn. This page checks none of that: a stored signature is not a verified one.')}
      {command('handoff list', path)}
    </div>
  );
}

type Ok = Extract<ConversationView, { kind: 'ok' }>;

/** What the record holds, in one line. A count, never a judgement. */
function summary({ threadFits, consents, decisions, handoffs }: Ok): string {
  const part = (list: Held<Records<unknown>>, one: string) =>
    (list === 'unfit' ? `a list of ${one}s that cannot be read` : !!list?.total && plural(list.total, one));
  const parts = [
    part(consents, 'consent receipt'),
    part(decisions, 'decision-context receipt'),
    part(handoffs, 'handoff'),
    !threadFits && 'a conversation thread that cannot be read',
  ].filter(Boolean);
  return `Recorded: ${parts.join(', ')}.`;
}

const NOTHING: Ok = { kind: 'ok', total: 0, threadFits: true, consents: null, decisions: null, handoffs: null };

export default function ConversationSection({ view, runId, path }: {
  view: ConversationView; runId: string; path: string | null;
}) {
  if (view.kind === 'malformed') return malformed('conversation');
  const record = view.kind === 'ok' ? view : NOTHING;
  return (
    <div role="region" aria-label={`Conversation records of run ${runId}`} className="space-y-5">
      {record.total === 0 && record.threadFits ? (
        <EmptyState message="This run stored no consent receipt, decision-context receipt or handoff." hint={HITL_NOTICE} />
      ) : (
        <Summary testId="conversation-summary" text={summary(record)} boundary={HITL_NOTICE} />
      )}
      <Consents list={record.consents} runId={runId} path={path} />
      {record.threadFits ? (
        <>
          <Decisions list={record.decisions} path={path} />
          <Handoffs list={record.handoffs} path={path} />
        </>
      ) : (
        <div className="space-y-1.5">
          <Heading>Decisions and handoffs</Heading>
          <p role="alert" className="text-xs text-[var(--color-status-failure)]">
            facets.conversation is malformed: the conversation thread of this run does not fit the record shape.
            The two commands below print that and nothing else, so no receipt or handoff of theirs is shown.
          </p>
          {command('context show', path)}
          {command('handoff list', path)}
        </div>
      )}
      <div className="space-y-1.5">
        <Heading>Checks that stay in the CLI</Heading>
        {note('This page does not check a signed attestation of the consent receipts: that needs two files, which the page does not take. It does not check the decision-context receipts either; the Commands tab can, on a server started with --console-read. These commands check both:')}
        {command('consent verify-attestation', path)}
        {command('context verify', path)}
      </div>
      <div className="space-y-1.5">
        <Heading>Commands that change records</Heading>
        {note('The console does not change records yet, so these are copy only. attest needs your private key.')}
        {command('consent record', path)}
        {command('consent withdraw', path)}
        {command('consent attest', path)}
      </div>
    </div>
  );
}

export function conversationCount(view: ConversationView): number | 'unreadable' {
  if (view.kind === 'malformed' || (view.kind === 'ok' && !view.total && !view.threadFits)) return 'unreadable';
  return view.kind === 'ok' ? view.total : 0;
}

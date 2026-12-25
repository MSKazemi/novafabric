// The trust and liability section of "Records of a run" (nova model chain show / trust-path show /
// insurance liability show). Experimental. Stored values only: no chain is walked, no head is
// computed, no signature is checked and nothing is attributed.
import { novaCommand, pathWord, placeholder, type CommandOption } from '../../lib/shell';
import type { TrustView } from '../../lib/trustRecords';
import EmptyState from '../ui/EmptyState';
import { CommandLine, Faint, Heading, Mono, RecordTable, Summary, Unfit, count, digest, note, plural } from './recordParts';

// What the three commands print, word for word.
export const MODEL_BOUNDARY = "NovaFabric records and verifies a model's declared training provenance by reference and digest. It does not train, fine-tune, distill, align or serve models, and it does not certify that any training was safe, lawful or unpoisoned.";
export const TRUST_BOUNDARY = 'NovaFabric records and verifies evidence about cross-org trust; it is never a CA, PKI root, identity provider, notary, transparency service or trust authority. A valid trust path proves the delegation chain composes to a verifier-pinned anchor - not that the foreign evidence is correct (ADR-0168).';
export const LIABILITY_BOUNDARY = 'Evidence supports, never determines, an insurance or legal outcome — NovaFabric does not assign fault, decide coverage, adjudicate a claim or pay out (ADR-0170).';
export const LIABILITY_TITLE = 'Liability-attribution chain (evidence, not a fault finding)';
export const UNVERIFIED = 'UNVERIFIED; run `nova trust-path verify --anchor ORG=PUBKEY.pem` to walk it.';
export const NO_CHAIN = 'no checkpoint chain recorded';
export const NO_PATH = 'No trust path recorded (facets.federation.trust_path absent).';
export const NO_LIABILITY = 'No liability chain recorded (absent means not recorded — not that no party contributed).';

/** Parents drawn for one checkpoint; a merged one may name many. */
const PARENT_LIMIT = 20;

type Command = 'chain show' | 'path show' | 'liability show' | 'chain verify' | 'path verify';

/** The command that prints or checks the same records. None of these writes. */
export function trustCommand(command: Command, capsulePath: string | null | undefined): string {
  const capsule: CommandOption = ['--capsule', pathWord(capsulePath)];
  switch (command) {
    case 'chain show':
      return novaCommand('nova model chain show', { options: [capsule] });
    case 'path show':
      return novaCommand('nova trust-path show', { options: [capsule] });
    case 'liability show':
      return novaCommand('nova insurance liability show', { options: [capsule] });
    case 'chain verify':
      return novaCommand('nova model chain verify', { options: [capsule] });
    case 'path verify':
      return novaCommand('nova trust-path verify', { options: [capsule, ['--anchor', placeholder('anchor')]] });
  }
}

const command = (name: Command, path: string | null) => (
  <CommandLine testId={`trust-command-${name.replace(' ', '-')}`} text={trustCommand(name, path)} />
);

function Chain({ model, path }: { model: TrustView['model']; path: string | null }) {
  const title = 'Checkpoint chain';
  if (model === 'unfit') return <Unfit title={title} what="model-provenance record">{command('chain show', path)}</Unfit>;
  const hops = model?.hops ?? [];
  return (
    <div className="space-y-1.5">
      <RecordTable
        named
        title={title}
        filter={<p className="text-[11px] text-[var(--color-text-muted)] [overflow-wrap:anywhere]">Model: {model?.id ?? '-'}</p>}
        columns={['Checkpoint', 'Stage', 'Checkpoint digest', 'Parents']}
        rows={hops.map((h, i) => [
          <Mono key="c">[{i}] {h.id}</Mono>,
          h.stage,
          digest(h.digest, ''),
          <span key="p">
            {h.parents.length ? h.parents.slice(0, PARENT_LIMIT).map((p, n) => <span key={n} className="block">{digest(p, '')}</span>) : 'none (root)'}
            {h.parents.length > PARENT_LIMIT && <Faint>and {count(h.parents.length - PARENT_LIMIT)} more parents</Faint>}
          </span>,
        ])}
        total={hops.length}
        defects={[]}
        empty={NO_CHAIN}
      />
      {note(MODEL_BOUNDARY)}
      {note('The command also says whether the chain is intact, unbound, broken or absent. It works that out by walking the chain; this page does not walk it.')}
      {command('chain show', path)}
    </div>
  );
}

function TrustPath({ hops, path }: { hops: TrustView['trustPath']; path: string | null }) {
  const title = 'Trust path';
  if (hops === 'unfit') return <Unfit title={title} what="trust path">{command('path show', path)}</Unfit>;
  return (
    <div className="space-y-1.5">
      <RecordTable
        named
        title={title}
        filter={hops && <p className="text-[11px] text-[var(--color-text)]">{count(hops.length)} hop(s) - {UNVERIFIED}</p>}
        columns={['Hop', 'From organisation', 'To organisation', 'Statement digest', 'Anchor digest', 'Maximum path length']}
        rows={(hops ?? []).map((h, i) => [
          <Mono key="h">[{i}]</Mono>,
          <span key="f" className="font-mono">{h.from}</span>,
          <span key="t" className="font-mono">{h.to}</span>,
          digest(h.statement, ''),
          digest(h.anchor, ''),
          h.maxLength ?? '-',
        ])}
        total={hops?.length ?? 0}
        defects={[]}
        empty={NO_PATH}
      />
      {note(TRUST_BOUNDARY)}
      {command('path show', path)}
    </div>
  );
}

function Liability({ edges, path }: { edges: TrustView['liability']; path: string | null }) {
  if (edges === 'unfit') return <Unfit title={LIABILITY_TITLE} what="liability chain">{command('liability show', path)}</Unfit>;
  return (
    <div className="space-y-1.5">
      <RecordTable
        named
        title={LIABILITY_TITLE}
        columns={['Role', 'Party', 'Acted as', 'Basis', 'Contribution']}
        rows={(edges ?? []).map((e, i) => [
          <Mono key="r">[{i}] {e.role}</Mono>,
          digest(e.party, '-'),
          digest(e.actedAs, '-'),
          digest(e.basis, '-'),
          e.marker,
        ])}
        total={edges?.length ?? 0}
        defects={[]}
        empty={NO_LIABILITY}
      />
      {note(LIABILITY_BOUNDARY)}
      {note('A contribution marker records what a named source asserted, not that it is true. This page shows the chain stored in the run; the command can also read one from a file.')}
      {command('liability show', path)}
    </div>
  );
}

/** What the record holds, in one line. A count, never a judgement. */
function summary({ model, trustPath, liability }: TrustView): string {
  const unread = 'that cannot be read';
  const parts = [
    model === 'unfit' ? `a model-provenance record ${unread}`
      : model && (model.hops.length ? `a checkpoint chain of ${plural(model.hops.length, 'hop')}` : 'a model ID with no checkpoint chain'),
    trustPath === 'unfit' ? `a trust path ${unread}` : trustPath && `a trust path of ${plural(trustPath.length, 'hop')}`,
    liability === 'unfit' ? `a liability chain ${unread}`
      : liability && `a liability chain of ${plural(liability.length, 'entry', 'entries')}`,
  ].filter(Boolean);
  return `Recorded: ${parts.join(', ')}.`;
}

export default function TrustSection({ view, runId, path }: { view: TrustView; runId: string; path: string | null }) {
  return (
    <div role="region" aria-label={`Trust and liability records of run ${runId}`} className="space-y-5">
      {view.total === 0 ? (
        <EmptyState message="This run recorded no model provenance, trust path or liability chain." />
      ) : (
        <Summary testId="trust-summary" text={summary(view)} />
      )}
      <Chain model={view.model} path={path} />
      <TrustPath hops={view.trustPath} path={path} />
      <Liability edges={view.liability} path={path} />
      <div className="space-y-1.5">
        <Heading>Checks that stay in the CLI</Heading>
        {note('This page checks nothing: it walks no chain, computes no head, verifies no signature and attributes nothing. These commands check the checkpoint chain and the trust path:')}
        {command('chain verify', path)}
        {command('path verify', path)}
      </div>
    </div>
  );
}

export function trustCount(view: TrustView): number {
  return view.total;
}

// The media provenance section of "Records of a run" (nova provenance show / output / watermark
// show). Experimental. Stored results only: nothing is compared again.
import type { ReactNode } from 'react';
import {
  bindingFailed,
  type BindingCounts, type BoundManifest, type ManifestBlock, type MediaProvenanceView,
  type WatermarkBlock, type WatermarkClaim,
} from '../../lib/mediaProvenance';
import { novaCommand, pathWord, type CommandOption } from '../../lib/shell';
import EmptyState from '../ui/EmptyState';
import StatusMark, { type StatusTone } from '../ui/primitives/StatusMark';
import ProvenanceVerify from './ProvenanceVerify';
import { CommandLine, Faint, Lines, Mono, RecordTable, Short, malformed } from './recordParts';

export const NOT_RECHECKED = 'Stored in the run record and not checked again here.';
// The sentence `nova provenance` prints under every answer (trust/provenance/_honesty.py).
export const HONESTY_LINE = 'NovaFabric verifies manifests and records claims. It does not assert that content is authentic, un-manipulated, watermarked, or Art. 50-compliant.';

const NO_VERIFIER = 'no_offline_cert_chain_verifier';

type Command = 'show' | 'output' | 'watermark show' | 'verify' | 'bind';

/** The command that prints the same record. Without a path the gap is shown. */
export function provenanceCommand(command: Command, capsulePath: string | null | undefined): string {
  const options: CommandOption[] = [['--capsule', pathWord(capsulePath)]];
  switch (command) {
    case 'show': return novaCommand('nova provenance show', { options });
    case 'output': return novaCommand('nova provenance output', { options });
    case 'watermark show': return novaCommand('nova provenance watermark show', { options });
    case 'verify': return novaCommand('nova provenance verify', { options });
    case 'bind': return novaCommand('nova provenance bind', { options });
  }
}

const plural = (n: number, word: string) => `${n.toLocaleString('en-US')} ${word}${n === 1 ? '' : 's'}`;

function Check({ tone, children }: { tone: StatusTone; children: ReactNode }) {
  return (
    <span className={`flex items-start gap-1.5 ${tone === 'failure' ? 'text-[var(--color-status-failure)]' : ''}`}>
      <StatusMark tone={tone} className="mt-[3px]" />
      <span>{children}</span>
    </span>
  );
}

function certificateWords(m: BoundManifest): string {
  if (m.certChainOk !== null) {
    return `Certificate chain recorded as ${m.certChainOk ? 'valid' : 'not valid'}`;
  }
  if (m.certChainReason === NO_VERIFIER) return 'Certificate chain not checked: no offline verifier';
  return m.certChainReason ? `Certificate chain not checked: ${m.certChainReason}` : 'Certificate chain not checked';
}

/** What the record says of the run as a whole. The strongest thing in the panel. */
function Verdict({ counts }: { counts: BindingCounts }) {
  const { total, matched, failed, undeclared } = counts;
  let tone: StatusTone = 'neutral';
  let words = 'No manifest was bound to the media of this run.';
  if (failed > 0) {
    tone = 'failure';
    words = `${failed.toLocaleString('en-US')} of ${plural(total, 'binding')} failed when recorded`;
  } else if (total > 0 && matched === total) {
    tone = 'success';
    words = total === 1 ? 'The binding matched when recorded' : `All ${plural(total, 'binding')} matched when recorded`;
  } else if (total > 0) {
    words = `${matched.toLocaleString('en-US')} of ${plural(total, 'binding')} matched when recorded; `
      + `${undeclared.toLocaleString('en-US')} without a declared hash binding`;
  }
  return (
    <p data-testid="provenance-verdict" className="flex items-start gap-2 text-sm font-medium text-[var(--color-text)]">
      <StatusMark tone={tone} size={12} className="mt-1" />
      <span>{words}</span>
    </p>
  );
}

function manifestRow(m: BoundManifest): [ReactNode, ReactNode] {
  return [
    <Lines>
      <Mono><Short value={m.content} /></Mono>
      <Faint>{m.direction === 'output' ? 'Output of the run' : 'Input to the run'}</Faint>
      <Faint>{m.kind} manifest <span className="font-mono"><Short value={m.manifest} /></span></Faint>
      <Faint>Signer: {m.signer ?? 'none recorded'}</Faint>
    </Lines>,
    <Lines>
      <Check tone={m.activeOk ? 'success' : 'failure'}>
        {m.activeOk ? 'Active manifest resolved' : 'Active manifest did not resolve'}
      </Check>
      {m.bindingOk === null
        ? <Check tone="neutral">No hash binding declared</Check>
        : (
          <Check tone={m.bindingOk ? 'success' : 'failure'}>
            {m.bindingOk ? 'Hash binding matched' : 'Hash binding did not match'}
          </Check>
        )}
      <Check tone="neutral">{certificateWords(m)}</Check>
      <Faint>
        {m.boundAgainst === 'blob_bytes'
          ? 'Compared with the stored bytes'
          : 'Compared with the recorded hash, not the bytes'}
        {m.bytesCaptured ? '; manifest bytes kept' : '; manifest digest only'}
      </Faint>
    </Lines>,
  ];
}

const claimed = (v: boolean | null) => (v === null ? 'unknown' : v ? 'yes' : 'no');

function receiptRow(m: BoundManifest): [ReactNode, ReactNode] {
  return [
    <Lines>
      <Mono><Short value={m.content} /></Mono>
      <Faint>Model: {m.producingModel ?? 'none recorded'}</Faint>
      <Faint>Run: {m.producingRunId ?? 'none recorded'}</Faint>
    </Lines>,
    <Lines>
      <span className="block">Marking claimed: {claimed(m.markingClaimed)}</span>
      <Faint>
        Receipt: {m.receipt ? <span className="font-mono"><Short value={m.receipt} /></span> : 'none recorded'}
      </Faint>
    </Lines>,
  ];
}

function claimRow(c: WatermarkClaim): [ReactNode, ReactNode] {
  return [
    <Lines>
      <Mono><Short value={c.content} /></Mono>
      <Faint>Method: {c.method}</Faint>
    </Lines>,
    <Lines>
      <span className="block">{c.present === null ? 'Nothing claimed' : c.present ? 'Claimed present' : 'Claimed absent'}</span>
      <Faint>Source: {c.source}</Faint>
    </Lines>,
  ];
}

function Manifests({ block, path }: { block: ManifestBlock; path: string | null }) {
  const show = <CommandLine testId="provenance-command-show" text={provenanceCommand('show', path)} />;
  const output = <CommandLine testId="provenance-command-output" text={provenanceCommand('output', path)} />;
  if (block.kind === 'malformed') return malformed('media provenance');
  if (block.kind === 'absent') {
    return (
      <RecordTable
        title="Manifests bound to content" columns={['Content and manifest', 'Stored checks']}
        rows={[]} total={0} defects={[]} command={show}
        empty="No manifest record in this run."
      />
    );
  }
  return (
    <>
      <Verdict counts={block.counts} />
      <p className="text-[11px] text-[var(--color-text-muted)]">
        {plural(block.partsScanned, 'media part')} scanned, {plural(block.manifestsFound, 'manifest')} found.
        Record version {block.schemaVersion}.
      </p>
      {block.refused.length > 0 && (
        <div role="note" className="rounded border border-[var(--color-border)] bg-[var(--color-pending-tint)] p-2 text-[11px] text-[var(--color-text-muted)]">
          <p>
            {plural(block.refused.length, 'media file')} not read when the record was made.
            Those parts were compared with the recorded hash instead of the bytes.
          </p>
          <ul className="mt-1 font-mono [overflow-wrap:anywhere]">
            {block.refused.map((r, i) => <li key={i}>{r}</li>)}
          </ul>
        </div>
      )}
      <RecordTable
        title="Manifests bound to content" columns={['Content and manifest', 'Stored checks']}
        rows={block.rows.map(manifestRow)} total={block.total}
        defects={block.defects} command={show}
        empty="The record lists no manifest."
      />
      <RecordTable
        title="Output receipts" columns={['Content and producer', 'Marking claim and receipt']}
        rows={block.outputs.map(receiptRow)} total={block.outputTotal}
        defects={[]} command={output}
        empty="No output receipt in this run."
      />
    </>
  );
}

function Watermarks({ block, path }: { block: WatermarkBlock; path: string | null }) {
  if (block.kind === 'malformed') return malformed('watermark claim');
  const ok = block.kind === 'ok';
  return (
    <RecordTable
      title="Watermark claims" columns={['Content and method', 'Claim and source']}
      rows={ok ? block.rows.map(claimRow) : []} total={ok ? block.total : 0}
      defects={ok ? block.defects : []}
      command={(
        <>
          <p className="text-[10px] text-[var(--color-text-faint)]">
            A claim of watermark presence is recorded; no detector is run. Nothing claimed is not a claim of absence.
          </p>
          <CommandLine testId="provenance-command-watermark" text={provenanceCommand('watermark show', path)} />
        </>
      )}
      empty="No watermark claim recorded."
    />
  );
}

type Read = Extract<MediaProvenanceView, { kind: 'read' }>;

export default function MediaProvenanceSection({ view, runId, path }: { view: Read; runId: string; path: string | null }) {
  if (view.manifests.kind === 'absent' && view.watermarks.kind === 'absent') {
    return (
      <EmptyState
        message="This run recorded no media provenance."
        hint={(
          <>
            To look for manifests in its capsule without changing it:{' '}
            <code data-testid="provenance-command-bind" className="font-mono text-[var(--color-text)] [overflow-wrap:anywhere]">
              {provenanceCommand('bind', path)}
            </code>
          </>
        )}
      />
    );
  }
  const anyFailed = view.manifests.kind === 'ok' && view.manifests.rows.some(bindingFailed);
  return (
    <div role="region" aria-label={`Media provenance of run ${runId}`} className="space-y-4">
      <p className="text-[11px] text-[var(--color-text-muted)]">
        The provenance manifests, output receipts and watermark claims the run recorded for its
        images, audio and video.
      </p>
      <Manifests block={view.manifests} path={path} />
      <Watermarks block={view.watermarks} path={path} />
      <div className="space-y-1 border-t border-[var(--color-border)] pt-3 text-[11px] text-[var(--color-text-muted)]">
        <p>
          {NOT_RECHECKED} {anyFailed ? 'To see why a check failed, compare again:' : 'To compare again:'}
        </p>
        <ProvenanceVerify runId={runId} />
        <CommandLine testId="provenance-command-verify" text={provenanceCommand('verify', path)} />
        <p>Binding a manifest changes the capsule, so it is copy only:</p>
        <CommandLine testId="provenance-command-bind" text={provenanceCommand('bind', path)} />
        <p className="text-[var(--color-text-faint)]">{HONESTY_LINE}</p>
      </div>
    </div>
  );
}

/** Entries the section holds, or a word for a record that cannot be counted. */
export function mediaProvenanceCount({ manifests, watermarks }: Read): number | 'unreadable' {
  if (manifests.kind === 'malformed' || watermarks.kind === 'malformed') return 'unreadable';
  return (manifests.kind === 'ok' ? manifests.total : 0) + (watermarks.kind === 'ok' ? watermarks.total : 0);
}

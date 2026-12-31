// What one run stored about itself, one section per kind of record, read once from the run
// record. Experimental. Stored results only: nothing is computed or compared again.
import { useEffect, useRef, useState } from 'react';
import { api } from '../../lib/api';
import { readConversation, type ConversationView } from '../../lib/conversationRecords';
import { readEmbodied, type EmbodiedView } from '../../lib/embodied';
import { FIELD_EDGE } from '../../lib/fieldClass';
import { RECORDS_ASKED, RECORDS_PARAM, takeRecordsRequest } from '../../lib/recordsView';
import { writeUrlParams } from '../../lib/useUrlState';
import { readFrontierSafety, type FrontierSafetyView } from '../../lib/frontierSafety';
import { readMediaProvenance, type MediaProvenanceView } from '../../lib/mediaProvenance';
import { readScience, type ScienceView } from '../../lib/science';
import { readTrustRecords, type TrustView } from '../../lib/trustRecords';
import ActionButton from '../ui/ActionButton';
import LoadError from '../ui/LoadError';
import { SkeletonRows } from '../ui/Skeleton';
import SegmentedControl from '../ui/primitives/SegmentedControl';
import ConversationSection, { conversationCommand, conversationCount } from './ConversationSection';
import EmbodiedSection, { embodiedCommand, embodiedCount } from './EmbodiedSection';
import FrontierSafetySection, { frontierSafetyCount, safetyCommand } from './FrontierSafetySection';
import MediaProvenanceSection, { mediaProvenanceCount, provenanceCommand } from './ProvenanceRecordPanel';
import ScienceSection, { scienceCommand, scienceCount } from './ScienceSection';
import TrustSection, { trustCommand, trustCount } from './TrustSection';
import { useSpokenEnd } from '@/components/ui/useStartAnnouncement';

type Kind = 'media' | 'safety' | 'embodied' | 'science' | 'conversation' | 'trust';

const KINDS: readonly Kind[] = ['media', 'safety', 'embodied', 'science', 'conversation', 'trust'];

const addressKind = () => new URLSearchParams(window.location.search).get(RECORDS_PARAM);
const namedKind = (): Kind => KINDS.find((k) => k === addressKind()) ?? 'media';

interface Read {
  runId: string;
  path: string | null;
  media: MediaProvenanceView;
  safety: FrontierSafetyView;
  embodied: EmbodiedView;
  science: ScienceView;
  conversation: ConversationView;
  trust: TrustView;
  findings: string[];
  /** A new read starts its section again, filters included. */
  serial: number;
}

// The leading space keeps the kind and its count two words to a screen reader.
const meta = (n: number | 'unreadable') => ` ${n === 0 ? 'none' : typeof n === 'number' ? n.toLocaleString('en-US') : n}`;

export default function RunRecordsPanel() {
  const [runId, setRunId] = useState('');
  const [kind, setKind] = useState<Kind>(namedKind);
  const field = useRef<HTMLInputElement>(null);
  const [read, setRead] = useState<Read | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [pending, setPending] = useState(false);
  // Only the answer to the newest request is shown.
  const ticket = useRef(0);

  const clear = () => {
    ticket.current += 1;
    setRead(null);
    setError(null);
    setPending(false);
  };

  // The palette opened this: the run id is what comes next.
  useEffect(() => {
    const focus = () => {
      if (!takeRecordsRequest()) return;
      setKind(namedKind());
      field.current?.focus();
      field.current?.scrollIntoView({ block: 'center' });
    };
    focus();
    window.addEventListener(RECORDS_ASKED, focus);
    return () => window.removeEventListener(RECORDS_ASKED, focus);
  }, []);

  // An address that names a kind goes on naming the one on screen.
  const choose = (next: Kind) => {
    setKind(next);
    if (addressKind() !== null) writeUrlParams({ [RECORDS_PARAM]: next }, 'replace');
  };

  useSpokenEnd(pending, read ? 'Record of the run: read.' : null);

  const load = async () => {
    clear();
    const mine = ticket.current;
    const id = runId.trim();
    setPending(true);
    try {
      const detail = await api.getRunManifest(id);
      if (mine !== ticket.current) return;
      setRead({
        runId: id,
        path: detail.capsule_path || null,
        media: readMediaProvenance(detail),
        safety: readFrontierSafety(detail),
        embodied: readEmbodied(detail),
        science: readScience(detail),
        conversation: readConversation(detail),
        trust: readTrustRecords(detail),
        findings: (detail.findings ?? []).map((f) => f.message),
        serial: mine,
      });
    } catch (e) {
      if (mine === ticket.current) setError(e);
    } finally {
      if (mine === ticket.current) setPending(false);
    }
  };

  return (
    <section aria-labelledby="run-records-title" className="rounded border border-[var(--color-border)] p-4 space-y-3">
      <div>
        <h2 id="run-records-title" className="text-sm font-medium text-[var(--color-text)]">
          Records of a run (experimental)
        </h2>
        <p className="text-xs text-[var(--color-text-muted)] mt-0.5">
          What a run stored about itself, one kind at a time. These are stored results: this page
          computes and compares nothing again. A check runs only when you ask for one.
        </p>
      </div>
      <form
        className="flex flex-wrap items-end gap-2"
        onSubmit={(e) => { e.preventDefault(); if (runId.trim()) void load(); }}
      >
        <label className="flex flex-col gap-1 text-[10px] text-[var(--color-text-faint)]">
          ID of the run
          <input
            ref={field}
            name="run-records-id"
            value={runId}
            onChange={(e) => { setRunId(e.target.value); clear(); }}
            autoComplete="off"
            className={`${FIELD_EDGE} w-64 max-w-full px-2 py-1 text-xs font-mono rounded bg-[var(--color-bg)] text-[var(--color-text)]`}
          />
        </label>
        <ActionButton onClick={load} pending={pending} disabled={!runId.trim()} variant="secondary">
          Read record
        </ActionButton>
      </form>
      {pending && <SkeletonRows rows={2} />}
      {error !== null && (
        <LoadError
          what="the run record"
          error={error}
          cli={{
            media: provenanceCommand('show', null),
            safety: safetyCommand('control show', null),
            embodied: embodiedCommand('odd show', null),
            science: scienceCommand('lab show', null),
            conversation: conversationCommand('consent show', null),
            trust: trustCommand('chain show', null),
          }[kind]}
        />
      )}
      {read && (
        <>
          {read.findings.map((m) => (
            <p key={m} role="alert" className="text-xs text-[var(--color-status-failure)]">{m}</p>
          ))}
          {read.media.kind === 'unavailable' ? (
            <p role="alert" className="text-xs text-[var(--color-status-failure)]">
              The record cannot be read: the capsule of this run is not on disk.
            </p>
          ) : (
            <>
              <SegmentedControl<Kind>
                radio
                aria-label="Kind of record"
                className="max-sm:flex-wrap"
                value={kind}
                onChange={choose}
                segments={[
                  { value: 'media', label: 'Media provenance', meta: meta(mediaProvenanceCount(read.media)) },
                  { value: 'safety', label: 'Frontier safety', meta: meta(frontierSafetyCount(read.safety)) },
                  { value: 'embodied', label: 'Embodied', meta: meta(embodiedCount(read.embodied)) },
                  { value: 'science', label: 'Science', meta: meta(scienceCount(read.science)) },
                  { value: 'conversation', label: 'Conversation', meta: meta(conversationCount(read.conversation)) },
                  { value: 'trust', label: 'Trust and liability', meta: meta(trustCount(read.trust)) },
                ]}
              />
              {kind === 'media' && (
                <MediaProvenanceSection key={read.serial} view={read.media} runId={read.runId} path={read.path} />
              )}
              {kind === 'safety' && (
                <FrontierSafetySection key={read.serial} view={read.safety} runId={read.runId} path={read.path} />
              )}
              {kind === 'embodied' && (
                <EmbodiedSection key={read.serial} view={read.embodied} runId={read.runId} path={read.path} />
              )}
              {kind === 'science' && (
                <ScienceSection key={read.serial} view={read.science} runId={read.runId} path={read.path} />
              )}
              {kind === 'conversation' && (
                <ConversationSection key={read.serial} view={read.conversation} runId={read.runId} path={read.path} />
              )}
              {kind === 'trust' && (
                <TrustSection key={read.serial} view={read.trust} runId={read.runId} path={read.path} />
              )}
            </>
          )}
        </>
      )}
    </section>
  );
}

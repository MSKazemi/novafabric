/**
 * Issue #276, second slice — from one alert, links to the evidence it points to (the run in
 * the Run Explorer, the run's Events view, its Integrity checks), built only from ids the
 * alert really carries. A missing id is named, never guessed; a link whose view the server
 * does not serve is replaced by the reason and how to enable it.
 */
import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import EvidenceLinks, { refDisplay } from '@/components/dashboard/triage/EvidenceLinks';
import { RUN_VIEW_GATE, alertEvidenceRefs, type EvidenceRef } from '@/components/dashboard/triage/evidenceRefs';
import { alertTriage, incidentTriage } from '@/components/dashboard/triage/triageModel';
import TriagePanel from '@/components/dashboard/triage/TriagePanel';
import { FEATURE_CAPABILITY } from '@/lib/featureGate';
import type { AlertRow, IncidentView } from '@/lib/api';

const sealAlert: AlertRow = {
  id: 'AUD-1',
  timestamp: '2026-11-20T10:00:00+00:00',
  event_type: 'ops.seal.verify_failed',
  severity: 'critical',
  subject: 'capsule:3f2a',
  outcome: 'delivered',
  endpoint_id: 'webhook-1',
  attempts: 1,
  capsule_dir: '/data/capsules/3f2a',
  claimed_run_id: 'run-1',
  first_divergence: { path: 'model-calls.jsonl', reason: 'modified', stream: 'model_calls', divergent_files: 2 },
};

const quotaAlert: AlertRow = {
  id: 'EVT-Q',
  timestamp: '2026-11-20T09:00:00Z',
  event_type: 'ops.quota.breached',
  severity: 'critical',
  subject: 'quota:capsules',
  outcome: 'emitted',
  endpoint_id: null,
  attempts: 0,
};

const byKind = (refs: EvidenceRef[]) => Object.fromEntries(refs.map((r) => [r.kind, r]));
const query = (href: string | null) => new URLSearchParams((href ?? '').split('?')[1] ?? '');

describe('alertEvidenceRefs — link building per id kind', () => {
  it('links the run, its Events view and its Integrity checks from the claimed run id, marked unverified', () => {
    const refs = byKind(alertEvidenceRefs(sealAlert, 'run-1'));

    expect(query(refs.run.href).get('tab')).toBe('runs');
    expect(query(refs.run.href).get('run')).toBe('run-1');
    expect(query(refs.run.href).has('view')).toBe(false);

    expect(query(refs.event.href).get('view')).toBe('events');
    expect(query(refs.event.href).get('run')).toBe('run-1');
    // The alert names no recorded event: no event is selected, and that is said.
    expect(query(refs.event.href).has('event')).toBe(false);
    expect(refs.event.id).toBeNull();
    expect(refs.event.missing).toMatch(/names no recorded event/);
    expect(refs.event.missing).toMatch(/model-calls\.jsonl/);

    expect(query(refs.evidence.href).get('view')).toBe('integrity');
    expect(refs.evidence.note).toMatch(/may not be the directory that failed \(\/data\/capsules\/3f2a\)/);
    expect(refs.evidence.note).toMatch(/Nothing is verified until you press Verify/);
    expect(refs.evidence.missing).toMatch(/no evidence bundle id/);

    for (const r of [refs.run, refs.event, refs.evidence]) {
      expect(r.unverified).toBe(true);
      expect(r.gate).toBe(RUN_VIEW_GATE);
      // A link carries stable ids only — never a token.
      expect(r.href).not.toMatch(/token/);
    }
    expect(refs.run.missing).toBeNull();
  });

  it('never links a rule: alerts carry no rule id', () => {
    const rule = byKind(alertEvidenceRefs(sealAlert, 'run-1')).rule;
    expect(rule.href).toBeNull();
    expect(rule.gate).toBeNull();
    expect(rule.missing).toMatch(/no rule id/);
    expect(rule.note).toBe('Routed to endpoint webhook-1.');
  });

  it("names the alert's own id as a delivery record or an ops event, never as a run event", () => {
    expect(byKind(alertEvidenceRefs(sealAlert, 'run-1')).event.note).toMatch(/AUD-1\) is its delivery record in the audit log/);
    expect(byKind(alertEvidenceRefs(quotaAlert, null)).event.note).toMatch(/EVT-Q\) is its ops event in the local events log/);
  });
});

describe('alertEvidenceRefs — missing ids', () => {
  it('builds no link and says what is missing when the alert carries no run id', () => {
    const refs = alertEvidenceRefs(quotaAlert, null);
    for (const r of refs) {
      expect(r.href).toBeNull();
      expect(r.linkText).toBeNull();
      expect(r.unverified).toBe(false);
      expect(r.missing).toBeTruthy();
    }
    expect(byKind(refs).run.missing).toMatch(/system condition \(subject quota:capsules\)/);
  });

  it('never derives a run from a seal subject', () => {
    const older = { ...sealAlert, claimed_run_id: null, capsule_dir: null, first_divergence: null };
    const refs = byKind(alertTriage(older).evidenceRefs);
    expect(refs.run.href).toBeNull();
    expect(refs.run.missing).toMatch(/capsule:3f2a is a digest of the signed payload, not a run id/);
    expect(JSON.stringify(Object.values(refs).map((r) => r.href))).not.toMatch(/3f2a/);
  });

  it('points to the verify command for a failed directory it cannot open', () => {
    const refs = byKind(alertEvidenceRefs({ ...sealAlert, claimed_run_id: null }, null));
    expect(refs.evidence.href).toBeNull();
    expect(refs.evidence.note).toMatch(/opens runs by run id, not capsules by directory/);
  });

  it('links nothing for a claimed run id that is not a plain ref', () => {
    const m = alertTriage({ ...sealAlert, claimed_run_id: '..' });
    expect(m.evidenceRefs.every((r) => r.href === null)).toBe(true);
  });

  it('adds no evidence section to an incident (its runs are linked authoritatively above)', () => {
    const inc = {
      id: 'inc-1', title: 't', classification: 'other', severity: 'low', status: 'open',
      occurred_at: '2026-11-01T08:00:00Z', run_ids: ['run-a'], deadlines: [],
    } as unknown as IncidentView;
    expect(incidentTriage(inc).evidenceRefs).toEqual([]);
  });
});

describe('capability gating of the linked views', () => {
  const ref = byKind(alertEvidenceRefs(sealAlert, 'run-1')).run;

  it('the Run Explorer gate is the runs capability', () => {
    expect(RUN_VIEW_GATE).toBe(FEATURE_CAPABILITY.runExplorer);
    expect(RUN_VIEW_GATE.capability).toBe('runs');
  });

  it('shows the link when the view is served, pending or unknown (the server stays authoritative)', () => {
    for (const s of [{ state: 'available' }, { state: 'pending' }, { state: 'unknown' }] as const) {
      expect(refDisplay(ref, s)).toEqual({ mode: 'link', href: ref.href });
    }
  });

  it('replaces the link with why and how to enable when the server does not serve the view', () => {
    const d = refDisplay(ref, { state: 'not-served', serverVersion: '0.100.0', dashboardVersion: '0.110.0' });
    expect(d.mode).toBe('unavailable');
    if (d.mode !== 'unavailable') return;
    expect(d.reason).toMatch(/novafabric 0\.100\.0 does not serve this view \("runs" is missing/);
    expect(d.enable).toBe("pip install --upgrade 'novafabric>=0.110.0'");
  });

  it('a reference without an id is "missing" whatever the capability says', () => {
    const rule = byKind(alertEvidenceRefs(sealAlert, 'run-1')).rule;
    expect(refDisplay(rule, { state: 'available' })).toEqual({ mode: 'missing' });
  });

  it('renders the unavailable state in words and no link', () => {
    render(
      <EvidenceLinks
        refs={alertEvidenceRefs(sealAlert, 'run-1')}
        capabilities={{ runs: { state: 'not-served', serverVersion: '0.100.0', dashboardVersion: '0.110.0' } }}
      />,
    );
    const run = screen.getByTestId('evidence-ref-run');
    expect(within(run).queryByRole('link')).toBeNull();
    expect(within(run).getByRole('note')).toHaveTextContent(/Not available here: Run Explorer/);
  });

  it('renders links with names that start with their visible text and say unverified', () => {
    render(<EvidenceLinks refs={alertEvidenceRefs(sealAlert, 'run-1')} capabilities={{ runs: { state: 'available' } }} />);
    const link = within(screen.getByTestId('evidence-ref-run')).getByRole('link');
    expect(link).toHaveTextContent('Open in the Run Explorer');
    expect(link).toHaveAccessibleName('Open in the Run Explorer (not verified): Run run-1');
    expect(within(screen.getByTestId('evidence-ref-event')).getByRole('link').getAttribute('href')).toMatch(/view=events/);
    expect(within(screen.getByTestId('evidence-ref-rule')).queryByRole('link')).toBeNull();
    expect(screen.getByTestId('evidence-ref-rule')).toHaveTextContent(/Missing: Alerts carry no rule id/);
  });
});

describe('in-app navigation from the evidence links', () => {
  it('a plain click opens the view in the app; a modified click keeps the href', () => {
    const onOpen = vi.fn();
    render(
      <EvidenceLinks refs={alertEvidenceRefs(sealAlert, 'run-1')} capabilities={{ runs: { state: 'available' } }} onOpen={onOpen} />,
    );
    const events = within(screen.getByTestId('evidence-ref-event')).getByRole('link');
    // fireEvent returns false when the default action was prevented.
    expect(fireEvent.click(events, { button: 0 })).toBe(false);
    expect(onOpen).toHaveBeenCalledWith('events', { runId: 'run-1' });

    onOpen.mockClear();
    const evidence = within(screen.getByTestId('evidence-ref-evidence')).getByRole('link');
    expect(fireEvent.click(evidence, { button: 0, ctrlKey: true })).toBe(true);
    expect(onOpen).not.toHaveBeenCalled();
  });

  it('labels the id on the Evidence row as a run id', () => {
    const refs = byKind(alertEvidenceRefs(sealAlert, 'run-1'));
    expect(refs.evidence.idLabel).toBe('run id');
    expect(refs.run.idLabel).toBeNull();
    render(<EvidenceLinks refs={Object.values(refs)} capabilities={{ runs: { state: 'available' } }} />);
    expect(screen.getByTestId('evidence-ref-evidence')).toHaveTextContent(/Evidence \(verification\)\s*run id run-1/);
  });
});

describe('TriagePanel shows the evidence section for an alert', () => {
  it('lists every reference, with links only where the alert carries an id', () => {
    render(<TriagePanel model={alertTriage(quotaAlert)} onClose={() => {}} />);
    const section = screen.getByTestId('triage-evidence-links');
    expect(within(section).getByRole('heading', { name: 'What this alert points to' })).toBeInTheDocument();
    expect(within(section).queryAllByRole('link')).toHaveLength(0);
    expect(within(section).getAllByText('Missing:')).toHaveLength(4);
  });

  it('has exactly one Run Explorer link for a claimed run, and passes in-app navigation through', () => {
    const onInvestigate = vi.fn();
    render(<TriagePanel model={alertTriage(sealAlert)} onClose={() => {}} loadRun={vi.fn()} onInvestigate={onInvestigate} />);
    const runLinks = screen.getAllByRole('link').filter((a) => /[?&]run=run-1(&|$)/.test(a.getAttribute('href') ?? '') && !/view=/.test(a.getAttribute('href') ?? ''));
    expect(runLinks).toHaveLength(1);
    fireEvent.click(runLinks[0], { button: 0 });
    expect(onInvestigate).toHaveBeenCalledWith('run', { runId: 'run-1' });
  });
});

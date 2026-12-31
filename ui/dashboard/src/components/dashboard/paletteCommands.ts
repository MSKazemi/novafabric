/**
 * Command-palette navigation entries (#283): one per sidebar view, each carrying
 * the exact CLI equivalent of the view where one exists (the same command the
 * view's "not available here" state names, `gate` in lib/tabRegistry.ts).
 * A view with no CLI equivalent carries none; nothing is invented.
 */
import { askForRecords, RECORDS_PARAM } from '../../lib/recordsView';
import type { NavGroup, Tab } from '../../lib/tabRegistry';
import { notifyUrlStateChanged, writeUrlParams } from '../../lib/useUrlState';
import type { Command } from '../ui/CommandPalette';

/** The sessions view of the Runs tab, which has no tab id of its own. */
export function openSessionsView(open: (tab: Tab) => void): void {
  open('runs');
  writeUrlParams({ sub: 'sessions', session: null, turn: null }, 'replace');
  notifyUrlStateChanged();
  // As after other journeys (#280): Tab starts in the view, not before the whole sidebar.
  document.getElementById('main-content')?.focus({ preventScroll: true });
}

/** The drift view of the Diff tab, which has no tab id of its own. */
export function openDriftView(open: (tab: Tab) => void): void {
  open('diff');
  writeUrlParams({ sub: 'drift' }, 'replace');
  notifyUrlStateChanged();
  document.getElementById('main-content')?.focus({ preventScroll: true });
}

/** One kind of "Records of a run" on the Evidence tab, ready for a run id. */
export function openRecordsView(open: (tab: Tab) => void, kind: 'media' | 'conversation'): void {
  open('evidence');
  writeUrlParams({ [RECORDS_PARAM]: kind }, 'replace');
  notifyUrlStateChanged();
  askForRecords();
}

export function navPaletteCommands(groups: readonly NavGroup[], open: (tab: Tab) => void): Command[] {
  const views = groups.flatMap((g) =>
    g.items.map((i): Command => {
      const cli = i.gate?.cli;
      return {
        id: `tab:${i.id}`,
        label: i.label,
        group: g.label,
        keywords: cli ? `${i.id} ${cli}` : i.id,
        ...(cli ? { cli } : {}),
        run: () => open(i.id),
      };
    }),
  );
  // After the views, which keep their order: the views inside a tab.
  const inside: Command[] = [];
  const runs = views.find((c) => c.id === 'tab:runs');
  if (runs) {
    inside.push({
      id: 'runs:sessions',
      label: `${runs.label} › Sessions`,
      group: runs.group,
      keywords: 'sessions turns conversation nova session list show',
      cli: 'nova session list',
      run: () => openSessionsView(open),
    });
  }
  const diff = views.find((c) => c.id === 'tab:diff');
  if (diff) {
    inside.push({
      id: 'diff:drift',
      label: `${diff.label} › Drift`,
      group: diff.group,
      keywords: 'drift behaviour changed nova drift detect fingerprint root-cause silent-failure',
      cli: 'nova drift collect',
      run: () => openDriftView(open),
    });
  }
  const evidence = views.find((c) => c.id === 'tab:evidence');
  if (evidence) {
    inside.push(
      {
        id: 'evidence:media',
        label: `${evidence.label} › Media provenance`,
        group: evidence.group,
        keywords: 'provenance manifest binding watermark c2pa nova provenance show verify output',
        cli: 'nova provenance verify --capsule CAPSULE_DIR',
        run: () => openRecordsView(open, 'media'),
      },
      {
        id: 'evidence:consent',
        label: `${evidence.label} › Consent receipts`,
        group: evidence.group,
        keywords: 'consent receipts subject withdrawn nova consent show verify conversation',
        cli: 'nova consent verify --capsule CAPSULE_DIR',
        run: () => openRecordsView(open, 'conversation'),
      },
    );
  }
  return [...views, ...inside];
}

/**
 * Buttons that are not action buttons showed only a spinner while they ran: "Load more",
 * "Retry" and the dashboard JSON download said nothing to a screen reader when pressed.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { readdirSync, readFileSync } from 'node:fs';
import { join, relative } from 'node:path';
import type { ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';

import TruncationNotice from '@/components/ui/TruncationNotice';
import { LoadFailedNotice } from '@/components/ui/SuggestionsNotice';
import { ToastProvider } from '@/lib/ToastContext';

const said = () => screen.getByTestId('announcer').textContent;

const CASES: Array<[string, (busy: boolean) => ReactNode, RegExp, string]> = [
  [
    'Load more',
    (busy) => <TruncationNotice shown={1} total={5} hasMore loadingMore={busy} onLoadMore={vi.fn()} />,
    /Load more/,
    'Load more: in progress.',
  ],
  [
    'Retry',
    (busy) => <LoadFailedNotice what="run ids" error="503" effect="Type the id." retrying={busy} onRetry={vi.fn()} />,
    /Retry loading run ids/,
    'Retry loading run ids: in progress.',
  ],
];

describe.each(CASES)('%s', (_label, view, button, announcement) => {
  it('announces that it started, and nothing for a load nobody asked for', () => {
    const { rerender } = render(<ToastProvider>{view(false)}</ToastProvider>);
    rerender(<ToastProvider>{view(true)}</ToastProvider>);
    expect(said()).toBe('');
    rerender(<ToastProvider>{view(false)}</ToastProvider>);
    fireEvent.click(screen.getByRole('button', { name: button }));
    rerender(<ToastProvider>{view(true)}</ToastProvider>);
    expect(said()).toBe(announcement);
  });
});

/** Busy buttons whose start another region of the same view already says. */
const SPOKEN_ELSEWHERE = new Set([
  'dashboard/tabs/kg/LineageAnalysisPanel.tsx', // "Scanning the lineage of …"
  'dashboard/tabs/runs/ExplorerPanels.tsx', // the loading line of the live region below
]);

it('every button with a spinner of its own announces its start', () => {
  const root = join(__dirname, '../../src/components');
  const silent = readdirSync(root, { recursive: true, encoding: 'utf8' })
    .filter((f) => f.endsWith('.tsx'))
    .filter((f) => {
      const source = readFileSync(join(root, f), 'utf8');
      return /<Button\b[^>]*?\spending=\{/.test(source)
        && !/useStartAnnouncement|<OperationStatus\b/.test(source);
    })
    .map((f) => relative(root, join(root, f)))
    .filter((f) => !SPOKEN_ELSEWHERE.has(f));
  expect(silent).toEqual([]);
});

/**
 * Sidebar row structure for the `g <key>` hover hint.
 *
 * The hint used to be absolutely positioned at the row's right edge, on top of
 * the badge/count slot, so on hover it covered the badge on every row that had
 * one. It now sits in flow after the badge. jsdom has no layout engine, so the
 * overlap itself is measured in tests/e2e/dashboard-sidebar.spec.ts; this file
 * pins the DOM contract that layout relies on, and that screen readers and
 * keyboard users see no change.
 */
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import Sidebar from '@/components/dashboard/Sidebar';

function renderSidebar(collapsed = false) {
  return render(
    <Sidebar
      tab="seal"
      onTabChange={vi.fn()}
      counts={{ evidence: 3 }}
      serverInfo={{ version: '0.101.0', base: 'http://localhost:4321' }}
      onDisconnect={vi.fn()}
      collapsed={collapsed}
      onToggleCollapse={vi.fn()}
      autoRefresh={false}
      onAutoRefreshChange={vi.fn()}
      onHelpOpen={vi.fn()}
    />,
  );
}

describe('sidebar shortcut hint', () => {
  it('sits in flow after the badge, never absolutely positioned over it', () => {
    renderSidebar();
    const row = screen.getByRole('button', { name: /^Seal/ });
    const hint = row.querySelector<HTMLElement>('[data-shortcut-hint]');
    expect(hint).not.toBeNull();
    expect(hint!.textContent).toBe('g s');
    expect(hint!.className).not.toMatch(/\babsolute\b/);
    expect(hint!.className).toMatch(/\bshrink-0\b/);
    // Shown on keyboard focus as well as hover (measured in the e2e spec).
    expect(hint!.className).toMatch(/group-hover:opacity-60/);
    expect(hint!.className).toMatch(/group-focus-visible:opacity-60/);
    // Last child: the badge comes before it, so the two never share a slot.
    expect(row.lastElementChild).toBe(hint);
    expect(hint!.previousElementSibling?.textContent).toBe('SoD');
  });

  it('keeps the badge and count visible and in the accessible name; the hint stays hidden from it', () => {
    renderSidebar();
    expect(screen.getByRole('button', { name: /^Seal\s*SoD$/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^Evidence\s*3$/ })).toBeInTheDocument();
    for (const hint of document.querySelectorAll('[data-shortcut-hint]')) {
      expect(hint.getAttribute('aria-hidden')).toBe('true');
    }
  });

  it('still names the shortcut in the row title', () => {
    renderSidebar();
    expect(screen.getByRole('button', { name: /^Seal/ })).toHaveAttribute('title', 'Seal — press g s');
  });

  it('is not rendered in the collapsed icon rail', () => {
    renderSidebar(true);
    expect(document.querySelectorAll('[data-shortcut-hint]')).toHaveLength(0);
  });
});

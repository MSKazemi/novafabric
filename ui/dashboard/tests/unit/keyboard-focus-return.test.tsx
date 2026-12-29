/**
 * Focus fixes found by the keyboard-only journeys in the browser gate (#280,
 * tests/e2e/keyboard-journeys.spec.ts). Each case pins one defect:
 *
 * - closing a dialog whose confirm button has `autoFocus` gave focus to
 *   <body>, not to the button that opened it;
 * - a trap that is switched off and on again gives focus back to the control
 *   that turned it on the second time, not the first;
 * - "Verify seal" is disabled while it runs, which drops focus in a browser;
 *   it gets focus back when the answer lands, but not if the user moved on or
 *   switched to another run meanwhile;
 * - the connect screen had an h1 but no main landmark.
 */
import { act, fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import ConfirmDialog from '@/components/ui/ConfirmDialog';
import { useFocusTrap } from '@/components/ui/primitives/Modal';
import ConnectPanel from '@/components/dashboard/ConnectPanel';
import { IntegrityPanel } from '@/components/dashboard/tabs/runs/ExplorerPanels';
import type { CapsuleVerifyResult } from '@/lib/api';

function Opener() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}>Delete run</button>
      {open && (
        <ConfirmDialog title="Delete run?" onConfirm={() => setOpen(false)} onCancel={() => setOpen(false)} />
      )}
    </>
  );
}

describe('dialog focus return', () => {
  it('gives focus back to the opener on Escape, even with an autoFocus confirm button', () => {
    render(<Opener />);
    const opener = screen.getByRole('button', { name: 'Delete run' });
    opener.focus();
    fireEvent.click(opener);

    const dialog = screen.getByRole('dialog', { name: 'Delete run?' });
    expect(dialog.contains(document.activeElement)).toBe(true);

    fireEvent.keyDown(document.activeElement!, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(document.activeElement).toBe(opener);
  });

  it('gives focus back to the opener after Cancel', () => {
    render(<Opener />);
    const opener = screen.getByRole('button', { name: 'Delete run' });
    opener.focus();
    fireEvent.click(opener);
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(document.activeElement).toBe(opener);
  });
});

function Toggled() {
  const [active, setActive] = useState(false);
  const ref = useFocusTrap(active, () => setActive(false));
  return (
    <>
      <button type="button" onClick={() => setActive(true)}>First opener</button>
      <button type="button" onClick={() => setActive(true)}>Second opener</button>
      <div ref={ref} tabIndex={-1}>
        {active && <button type="button" autoFocus>Inside</button>}
      </div>
    </>
  );
}

describe('focus trap switched on twice', () => {
  it('returns focus to the control that opened it this time', () => {
    render(<Toggled />);
    const first = screen.getByRole('button', { name: 'First opener' });
    const second = screen.getByRole('button', { name: 'Second opener' });

    first.focus();
    fireEvent.click(first);
    fireEvent.keyDown(document.activeElement!, { key: 'Escape' });
    expect(document.activeElement).toBe(first);

    second.focus();
    fireEvent.click(second);
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Inside' }));
    fireEvent.keyDown(document.activeElement!, { key: 'Escape' });
    expect(document.activeElement).toBe(second);
  });
});

function deferred<T>() {
  let resolve!: (v: T) => void;
  const promise = new Promise<T>((r) => { resolve = r; });
  return { promise, resolve };
}

const RESULT = { sealed: false, configured: null, message: 'No .seal/ directory.' } as unknown as CapsuleVerifyResult;

describe('Verify seal keeps keyboard focus', () => {
  it('refocuses the button when the answer lands, if focus fell to the page', async () => {
    const d = deferred<CapsuleVerifyResult>();
    render(<IntegrityPanel runId="R1" verify={() => d.promise} />);
    const button = screen.getByRole('button', { name: 'Verify seal' });
    button.focus();
    fireEvent.click(button);
    // A browser blurs a focused button when it becomes disabled; jsdom does not.
    (document.activeElement as HTMLElement | null)?.blur();
    expect(document.activeElement).toBe(document.body);

    await act(async () => { d.resolve(RESULT); await d.promise; });
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Verify again' }));
  });

  it('does not take focus back from a control the user moved to', async () => {
    const d = deferred<CapsuleVerifyResult>();
    render(
      <>
        <IntegrityPanel runId="R1" verify={() => d.promise} />
        <button type="button">Elsewhere</button>
      </>,
    );
    const button = screen.getByRole('button', { name: 'Verify seal' });
    button.focus();
    fireEvent.click(button);
    const elsewhere = screen.getByRole('button', { name: 'Elsewhere' });
    elsewhere.focus();

    await act(async () => { d.resolve(RESULT); await d.promise; });
    expect(document.activeElement).toBe(elsewhere);
  });

  it('does not take focus after the user switched to another run during the request', async () => {
    const d = deferred<CapsuleVerifyResult>();
    const verify = () => d.promise;
    const { rerender } = render(<IntegrityPanel runId="R1" verify={verify} />);
    const button = screen.getByRole('button', { name: 'Verify seal' });
    button.focus();
    fireEvent.click(button);
    (document.activeElement as HTMLElement | null)?.blur();

    // j/k moved to another run while R1 was still verifying.
    rerender(<IntegrityPanel runId="R2" verify={verify} />);
    await act(async () => { d.resolve(RESULT); await d.promise; });
    expect(document.activeElement).toBe(document.body);
  });

  it('does not take focus when the request was not started from the button', async () => {
    const verify = vi.fn(async () => RESULT);
    render(<IntegrityPanel runId="R1" verify={verify} />);
    // Clicked with a pointer: focus never was on the button.
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Verify seal' })); });
    expect(verify).toHaveBeenCalledOnce();
    expect(document.activeElement).toBe(document.body);
  });
});

describe('connect screen landmarks', () => {
  it('has one h1 inside a main landmark', () => {
    render(<ConnectPanel bootError={null} setBootError={vi.fn()} onConnected={vi.fn()} />);
    const main = screen.getByRole('main');
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
    expect(main.contains(screen.getByRole('heading', { level: 1 }))).toBe(true);
  });
});

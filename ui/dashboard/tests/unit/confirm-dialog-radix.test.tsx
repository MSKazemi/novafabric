/**
 * ConfirmDialog is built on Radix Dialog. These pin what the console needs from it:
 * a focus trap, Escape, focus back to the opener, a name and a description for a
 * screen reader, and that a dialog opened from another one closes alone.
 */
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import ConfirmDialog from '@/components/ui/ConfirmDialog';
import Modal from '@/components/ui/primitives/Modal';

function Opener(props: { pending?: boolean; body?: React.ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}>Delete run</button>
      {open && (
        <ConfirmDialog
          title="Delete run?"
          description="The capsule is removed from this machine."
          body={props.body}
          pending={props.pending}
          onConfirm={() => setOpen(false)}
          onCancel={() => setOpen(false)}
        />
      )}
    </>
  );
}

async function openDialog(user: ReturnType<typeof userEvent.setup>) {
  const opener = screen.getByRole('button', { name: 'Delete run' });
  await user.click(opener);
  return { opener, dialog: await screen.findByRole('dialog', { name: 'Delete run?' }) };
}

describe('ConfirmDialog on Radix Dialog', () => {
  it('is a modal dialog named by its title and described by its text', async () => {
    const user = userEvent.setup();
    render(<Opener />);

    const { dialog } = await openDialog(user);

    expect(dialog).toHaveAttribute('aria-modal', 'true');
    expect(dialog).toHaveAccessibleDescription('The capsule is removed from this machine.');
  });

  it('starts on Cancel, not on the button that does the action', async () => {
    const user = userEvent.setup();
    render(<Opener />);

    await openDialog(user);

    await waitFor(() => expect(screen.getByRole('button', { name: 'Cancel' })).toHaveFocus());
  });

  it('starts on the first field when the body asks for one', async () => {
    const user = userEvent.setup();
    render(<Opener body={<input aria-label="Type the run id" />} />);

    await openDialog(user);

    await waitFor(() => expect(screen.getByRole('textbox', { name: 'Type the run id' })).toHaveFocus());
  });

  it('keeps Tab and Shift+Tab inside the dialog', async () => {
    const user = userEvent.setup();
    render(<><Opener /><button type="button">Behind</button></>);
    const { dialog } = await openDialog(user);

    for (const shift of [false, false, false, true, true, true]) {
      await user.tab({ shift });
      expect(dialog.contains(document.activeElement)).toBe(true);
    }
  });

  it('closes on Escape and gives focus back to the opener', async () => {
    const user = userEvent.setup();
    render(<Opener />);
    const { opener } = await openDialog(user);

    await user.keyboard('{Escape}');

    expect(screen.queryByRole('dialog')).toBeNull();
    await waitFor(() => expect(opener).toHaveFocus());
  });

  it('stays open on Escape while the action runs', async () => {
    const user = userEvent.setup();
    render(<Opener pending />);
    await openDialog(user);

    await user.keyboard('{Escape}');

    expect(screen.getByRole('dialog', { name: 'Delete run?' })).toBeInTheDocument();
  });

  it('closes alone on Escape when another dialog is under it', async () => {
    const user = userEvent.setup();
    const outer = vi.fn();
    function Nested() {
      const [confirm, setConfirm] = useState(false);
      return (
        <Modal title="Run details" onClose={outer}>
          <button type="button" onClick={() => setConfirm(true)}>Delete run</button>
          {confirm && (
            <ConfirmDialog title="Delete run?" onConfirm={() => setConfirm(false)} onCancel={() => setConfirm(false)} />
          )}
        </Modal>
      );
    }
    render(<Nested />);
    const { dialog, opener } = await openDialog(user);
    await user.tab();
    expect(dialog.contains(document.activeElement)).toBe(true);

    await user.keyboard('{Escape}');

    expect(screen.queryByRole('dialog', { name: 'Delete run?' })).toBeNull();
    expect(outer).not.toHaveBeenCalled();
    await waitFor(() => expect(opener).toHaveFocus());
  });
});

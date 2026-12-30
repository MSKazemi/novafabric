/**
 * Four writes of the Admin tab were sent by one click: migrate a capsule, index runs, assign a
 * role and revoke one. Each now asks first, and the dialog names the command, the change and the
 * place it is written to. The routes behind them ask for no confirmation, so the dialog must not
 * say that the server does.
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const calls = vi.hoisted(() => ({
  capsuleMigrate: vi.fn(), ingestCapsule: vi.fn(), assignRole: vi.fn(), revokeRole: vi.fn(),
}));

vi.mock('@/lib/api', async (orig) => ({
  ...(await orig<typeof import('@/lib/api')>()),
  api: calls,
}));

import DatabaseOpsPanel from '@/components/dashboard/tabs/admin/DatabaseOpsPanel';
import IngestCapsulePanel from '@/components/dashboard/tabs/admin/IngestCapsulePanel';
import RoleManagementPanel from '@/components/dashboard/tabs/admin/RoleManagementPanel';

const type = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
const roles = () => render(<RoleManagementPanel rolesData={null} onChanged={vi.fn()} />);

function fillMigrate(source = '/data/old run', output = '/data/exports/new') {
  render(<DatabaseOpsPanel />);
  type('Source path (v0.1.x capsule directory)', source);
  type('Output path (must not already exist)', output);
}

interface Write {
  name: string;
  open: () => void;
  button: string;
  title: string;
  call: keyof typeof calls;
  answer: unknown;
  sent: unknown[];
  command: string;
  says: string[];
}

const WRITES: Write[] = [
  {
    name: 'migrate a capsule',
    open: () => fillMigrate(),
    button: 'Migrate capsule', title: 'Migrate capsule?',
    call: 'capsuleMigrate',
    answer: { ok: true, source: 's', output: 'o', note: 'Migration complete' },
    sent: ['/data/old run', '/data/exports/new'],
    command: "nova migrate '/data/old run' --output /data/exports/new",
    says: ['The source is not modified', '/data/exports/new', 'refuses a path that already exists'],
  },
  {
    name: 'ingest one run',
    open: () => { render(<IngestCapsulePanel />); type('Run ID', ' run-7 '); },
    button: 'Ingest', title: 'Ingest run?',
    call: 'ingestCapsule', answer: { ok: true, is_new: true }, sent: [{ run_id: 'run-7' }],
    command: 'nova ingest-capsule run-7',
    says: ['run-7', 'Capsule files are not changed', 'registry.db'],
  },
  {
    name: 'ingest all runs',
    open: () => { render(<IngestCapsulePanel />); fireEvent.click(screen.getByLabelText('Re-index all')); },
    button: 'Ingest', title: 'Ingest all runs?',
    call: 'ingestCapsule', answer: { ok: true, indexed: 3 }, sent: [{ all: true }],
    command: 'nova ingest-capsule --all',
    says: ['every capsule', 'Capsule files are not changed', 'registry.db'],
  },
  {
    name: 'assign a role',
    open: () => { roles(); type('Subject (user / token fingerprint) to assign', 'ann@example.com'); type('Role to assign', 'writer'); },
    button: 'Assign', title: 'Assign role?',
    call: 'assignRole', answer: { ok: true, subject: 'ann@example.com', role: 'writer' }, sent: ['ann@example.com', 'writer'],
    command: 'nova server assign-role ann@example.com writer',
    says: ['ann@example.com gets the role writer', 'registry.db'],
  },
  {
    name: 'revoke a role',
    open: () => { roles(); type('Subject (user / token fingerprint) to revoke', 'ann@example.com'); type('Role to revoke', 'auditor'); },
    button: 'Revoke', title: 'Revoke role?',
    call: 'revokeRole', answer: { ok: true, subject: 'ann@example.com', role: 'auditor' }, sent: ['ann@example.com', 'auditor'],
    command: 'nova server revoke-role ann@example.com auditor',
    says: ['ann@example.com loses the role auditor', 'The access that this role gives them ends', 'workspaces or service accounts', 'registry.db'],
  },
];

beforeEach(() => { Object.values(calls).forEach((c) => c.mockReset()); });

describe.each(WRITES)('$name', (w) => {
  function ask() {
    w.open();
    const opener = screen.getByRole('button', { name: w.button });
    opener.focus();
    fireEvent.click(opener);
    return { opener, dialog: screen.getByRole('dialog', { name: w.title }) };
  }
  const nothingSent = () => Object.values(calls).forEach((c) => expect(c).not.toHaveBeenCalled());

  it('sends nothing before the answer, and says what will happen', () => {
    const { dialog } = ask();
    nothingSent();
    expect([...dialog.querySelectorAll('code')].map((c) => c.textContent)).toContain(w.command);
    for (const text of w.says) expect(dialog.textContent).toContain(text);
    expect(dialog.textContent).not.toMatch(/server (asks|requires|needs)|confirmed/i);
  });

  it.each([
    ['Cancel', () => fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))],
    ['Escape', () => fireEvent.keyDown(document.activeElement!, { key: 'Escape' })],
  ])('%s sends nothing and gives focus back to the button', (_how, leave) => {
    const { opener } = ask();
    leave();
    expect(screen.queryByRole('dialog')).toBeNull();
    nothingSent();
    expect(document.activeElement).toBe(opener);
  });

  it('sends one request after the confirmation, and holds the dialog until the answer', async () => {
    let finish: (v: unknown) => void = () => {};
    calls[w.call].mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    const { opener, dialog } = ask();
    const confirm = within(dialog).getByRole('button', { name: w.button });
    fireEvent.click(confirm);
    fireEvent.click(confirm);
    fireEvent.keyDown(document.activeElement!, { key: 'Escape' });
    expect(screen.getByRole('dialog', { name: w.title })).toBeInTheDocument();
    await act(async () => finish(w.answer));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(calls[w.call].mock.calls).toEqual([w.sent]);
    expect(document.activeElement).toBe(opener);
  });

  it('shows a refusal in the panel and gives focus back', async () => {
    calls[w.call].mockRejectedValue(new Error('refused by the server'));
    const { opener, dialog } = ask();
    fireEvent.click(within(dialog).getByRole('button', { name: w.button }));
    expect(await screen.findByText('refused by the server')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).toBeNull();
    // React gives the focus back just after the dialog is removed.
    await waitFor(() => expect(document.activeElement).toBe(opener));
  });
});

describe('where the migrated copy goes', () => {
  const dialogText = () => screen.getByRole('dialog').textContent ?? '';
  const submit = () => fireEvent.click(screen.getByRole('button', { name: 'Migrate capsule' }));

  it('names the exports folder for a relative output, and says a terminal resolves it differently', () => {
    fillMigrate('/data/old', 'new-copy');
    submit();
    expect(within(screen.getByRole('dialog')).getByText('$NOVAFABRIC_HOME/exports/new-copy')).toBeInTheDocument();
    expect(dialogText()).toContain('use full paths in a terminal');
  });

  it('adds no such note when both paths are full', () => {
    fillMigrate('/data/old', '/data/exports/new');
    submit();
    expect(dialogText()).not.toContain('use full paths in a terminal');
  });
});

describe('revoking the admin role', () => {
  it('says that the last admin cannot be removed, only for that role', () => {
    roles();
    type('Subject (user / token fingerprint) to revoke', 'ann@example.com');
    const text = () => {
      fireEvent.click(screen.getByRole('button', { name: 'Revoke' }));
      const t = screen.getByRole('dialog').textContent;
      fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
      return t;
    };
    expect(text()).not.toContain('last admin');
    type('Role to revoke', 'admin');
    expect(text()).toContain('last admin');
  });
});

describe('a value that starts with -', () => {
  const line = (button: string) => {
    fireEvent.click(screen.getByRole('button', { name: button }));
    return [...screen.getByRole('dialog').querySelectorAll('code')].map((c) => c.textContent);
  };

  it('is written after -- for a run, so that it cannot index every run', () => {
    render(<IngestCapsulePanel />);
    type('Run ID', '--all');
    expect(line('Ingest')).toContain('nova ingest-capsule -- --all');
  });

  it('is written after -- for the source of a migration', () => {
    fillMigrate('--overwrite', '/data/new');
    expect(line('Migrate capsule')).toContain('nova migrate --output /data/new -- --overwrite');
  });

  it.each([['assign', 'Assign'], ['revoke', 'Revoke']])('is written after -- for a subject to %s', (verb, button) => {
    roles();
    type(`Subject (user / token fingerprint) to ${verb}`, '--help');
    type(`Role to ${verb}`, 'writer');
    expect(line(button)).toContain(`nova server ${verb}-role -- --help writer`);
  });
});

import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import SupportHandoff from '@/components/dashboard/SupportHandoff';
import ConnectPanel from '@/components/dashboard/ConnectPanel';
import DoctorPanel from '@/components/dashboard/tabs/admin/DoctorPanel';

const { doctorMock } = vi.hoisted(() => ({ doctorMock: vi.fn() }));
vi.mock('@/lib/api', () => ({
  ping: vi.fn(), validateToken: vi.fn(), setConnection: vi.fn(),
  getConnection: () => ({ token: null, base: '' }),
  api: { doctor: doctorMock },
}));

const clipboardDescriptor = Object.getOwnPropertyDescriptor(navigator, 'clipboard');

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  if (clipboardDescriptor) Object.defineProperty(navigator, 'clipboard', clipboardDescriptor);
  else Reflect.deleteProperty(navigator, 'clipboard');
});

describe('local support handoff', () => {
  it('copies only a static CLI command, without leaking a token or sending diagnostics', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });
    const fetchMock = vi.fn();
    vi.stubGlobal('fetch', fetchMock);
    try {
      render(<SupportHandoff context="disconnected" />);
      fireEvent.click(screen.getByRole('button', { name: 'Copy nova support-bundle' }));
      await waitFor(() => expect(writeText).toHaveBeenCalledWith('nova support-bundle'));
      await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('nova support-bundle copied.'));
      expect(fetchMock).not.toHaveBeenCalled();
      expect(screen.getByText(/nothing is uploaded automatically/i)).toBeInTheDocument();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('provides a manual-copy fallback when the Clipboard API is unavailable', async () => {
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: undefined });
    render(<SupportHandoff context="health" />);
    fireEvent.click(screen.getByRole('button', { name: 'Copy nova doctor --troubleshoot' }));
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Select the command text'));
  });

  it('announces the same command again when it is copied a second time', async () => {
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: vi.fn().mockResolvedValue(undefined) } });
    render(<SupportHandoff context="disconnected" />);
    const status = screen.getByRole('status');
    fireEvent.click(screen.getByRole('button', { name: 'Copy nova doctor --troubleshoot' }));
    await waitFor(() => expect(status).toHaveTextContent('nova doctor --troubleshoot copied.'));
    const first = status.textContent;
    fireEvent.click(screen.getByRole('button', { name: 'Copy nova doctor --troubleshoot' }));
    await waitFor(() => expect(status.textContent).not.toBe(first));
    expect(status).toHaveTextContent('nova doctor --troubleshoot copied.');
  });

  it('shows offline guidance when the connection panel has an error', () => {
    render(<ConnectPanel bootError={{ message: 'Server is unreachable', kind: null }} setBootError={vi.fn()} onConnected={vi.fn()} />);
    expect(screen.getByRole('region', { name: 'Local troubleshooting' })).toBeInTheDocument();
    expect(screen.getByText(/Server is unreachable/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Copy nova doctor --troubleshoot' })).toBeInTheDocument();
  });

  it('shows a support handoff after a real failed doctor result', async () => {
    doctorMock.mockResolvedValue({ checks: [{ name: 'registry', ok: false, detail: 'unavailable' }] });
    render(<DoctorPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'nova doctor' }));
    expect(await screen.findByRole('region', { name: 'Local troubleshooting' })).toBeInTheDocument();
    expect(screen.getByText('unavailable')).toBeInTheDocument();
  });

  it('shows the troubleshooting handoff when the doctor request is refused', async () => {
    doctorMock.mockRejectedValue(new Error('access denied'));
    render(<DoctorPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'nova doctor' }));
    expect(await screen.findByRole('region', { name: 'Local troubleshooting' })).toBeInTheDocument();
    expect(screen.getByText('access denied')).toBeInTheDocument();
  });

  it('does not show troubleshooting on an idle connection form', () => {
    render(<ConnectPanel bootError={null} setBootError={vi.fn()} onConnected={vi.fn()} />);
    expect(screen.queryByRole('region', { name: 'Local troubleshooting' })).not.toBeInTheDocument();
  });

  it('clears stale failed-check guidance while refreshing the doctor result', async () => {
    const failed = { checks: [{ name: 'registry', ok: false, detail: 'unavailable' }] };
    const recovered = { checks: [{ name: 'registry', ok: true, detail: 'ready' }] };
    let resolveRecheck: (value: typeof recovered) => void = () => {};
    const recheck = new Promise<typeof recovered>((resolve) => { resolveRecheck = resolve; });
    doctorMock.mockResolvedValueOnce(failed).mockReturnValueOnce(recheck);

    render(<DoctorPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'nova doctor' }));
    expect(await screen.findByRole('region', { name: 'Local troubleshooting' })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'nova doctor' }));
    // Not `disabled`, which would drop the keyboard focus; a second press asks nothing.
    const running = screen.getByRole('button', { name: 'running…' });
    expect(running).toBeEnabled();
    expect(running).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(running);
    expect(doctorMock).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole('region', { name: 'Local troubleshooting' })).not.toBeInTheDocument();
    resolveRecheck(recovered);
    await screen.findByText('ready');
    expect(screen.queryByRole('region', { name: 'Local troubleshooting' })).not.toBeInTheDocument();
  });

  it('does not hide a failed overall doctor verdict when individual checks are empty', async () => {
    doctorMock.mockResolvedValue({ ok: false, checks: [] });
    render(<DoctorPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'nova doctor' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('overall diagnostic check reported a failure');
    expect(screen.getByRole('region', { name: 'Local troubleshooting' })).toBeInTheDocument();
  });

  it('does not show a failure handoff when doctor reports all checks healthy', async () => {
    doctorMock.mockResolvedValue({ checks: [{ name: 'registry', ok: true, detail: 'ready' }] });
    render(<DoctorPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'nova doctor' }));
    await screen.findByText('ready');
    expect(screen.queryByRole('region', { name: 'Local troubleshooting' })).not.toBeInTheDocument();
  });
});

describe('distinct support-handoff variants', () => {
  const variantCopy = [
    ['unauthorized', /did not accept this session token/i],
    ['forbidden', /refused this request \(HTTP 403\)/i],
    ['timeout', /did not answer in time/i],
    ['missing-extra', /optional extras are not installed/i],
  ] as const;

  it.each(variantCopy)('renders the %s guidance', (context, copy) => {
    render(<SupportHandoff context={context} />);
    expect(screen.getByRole('region', { name: 'Local troubleshooting' })).toHaveTextContent(copy);
  });

  it.each(['disconnected', 'health', 'unauthorized', 'forbidden', 'timeout', 'missing-extra'] as const)(
    '%s guidance never claims success, asks for a token, or shows the stored token',
    (context) => {
      localStorage.setItem('novafabric.serve-token', 'tok-SECRET-123');
      try {
        render(<SupportHandoff context={context} />);
        const region = screen.getByRole('region', { name: 'Local troubleshooting' });
        expect(region.textContent).not.toMatch(/\b(success|successful|succeeded|fixed|resolved|healthy|passed)\b/i);
        // Pasting the *commands* into a terminal is the intended flow; asking for a token is not.
        expect(region.textContent).not.toMatch(/\b(paste|enter|type)\b[^.]*\btoken\b/i);
        expect(document.body.innerHTML).not.toContain('tok-SECRET-123');
        expect(screen.getByRole('button', { name: 'Copy nova doctor --troubleshoot' })).toBeInTheDocument();
      } finally {
        localStorage.removeItem('novafabric.serve-token');
      }
    },
  );
});

describe('missing optional extra (#312)', () => {
  const OTLP = { name: 'otlp', missing: ['opentelemetry-proto'], install: "pip install 'novafabric[otlp]'" };
  const HEALTHY = [{ name: 'registry', ok: true, detail: 'ready' }];

  it('renders its own guidance: not a failed check, install then restart nova serve', () => {
    render(<SupportHandoff context="missing-extra" missingExtras={[OTLP]} />);
    const region = screen.getByRole('region', { name: 'Local troubleshooting' });
    expect(region).toHaveTextContent(/optional extras are not installed/i);
    expect(region).toHaveTextContent(/not a failed check/i);
    expect(region).toHaveTextContent(/restart nova serve/i);
    expect(region).toHaveTextContent("pip install 'novafabric[otlp]'");
    expect(region).toHaveTextContent('opentelemetry-proto');
    expect(screen.getByRole('button', { name: 'Copy nova doctor --check-extras' })).toBeInTheDocument();
  });

  it('copies the exact install command, and nothing else', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });
    render(<SupportHandoff context="missing-extra" missingExtras={[OTLP]} />);
    fireEvent.click(screen.getByRole('button', { name: "Copy pip install 'novafabric[otlp]'" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith("pip install 'novafabric[otlp]'"));
    expect(writeText).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent("pip install 'novafabric[otlp]' copied."));
  });

  it('lists at most three install commands and says how many more there are', () => {
    const extras = ['a2a', 'avro', 'nats', 'otlp', 'query'].map((name) => ({ name, missing: [], install: `pip install 'novafabric[${name}]'` }));
    render(<SupportHandoff context="missing-extra" missingExtras={extras} />);
    expect(screen.getAllByRole('button', { name: /^Copy pip install/ })).toHaveLength(3);
    expect(screen.getByText(/2 more optional extras are not installed/)).toBeInTheDocument();
  });

  it('never lists install commands in a failure context', () => {
    render(<SupportHandoff context="health" missingExtras={[OTLP]} />);
    expect(screen.queryByRole('button', { name: /^Copy pip install/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Copy nova doctor --check-extras' })).not.toBeInTheDocument();
  });

  it('DoctorPanel shows the missing-extra state when every check is ok but an extra is not installed', async () => {
    doctorMock.mockResolvedValue({
      ok: true,
      checks: HEALTHY,
      extras: [{ name: 'otlp', installed: false, missing: ['opentelemetry-proto'], install: "pip install 'novafabric[otlp]'" }],
    });
    render(<DoctorPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'nova doctor' }));
    const region = await screen.findByRole('region', { name: 'Local troubleshooting' });
    expect(region).toHaveTextContent(/not a failed check/i);
    expect(screen.getByRole('button', { name: "Copy pip install 'novafabric[otlp]'" })).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('DoctorPanel keeps the failure guidance when a check failed, even with an extra missing', async () => {
    doctorMock.mockResolvedValue({
      ok: false,
      checks: [{ name: 'registry', ok: false, detail: 'unavailable' }],
      extras: [{ name: 'otlp', installed: false, missing: ['opentelemetry-proto'] }],
    });
    render(<DoctorPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'nova doctor' }));
    const region = await screen.findByRole('region', { name: 'Local troubleshooting' });
    expect(region).toHaveTextContent(/A health check failed/);
    expect(region).not.toHaveTextContent(/not a failed check/i);
  });

  it('DoctorPanel shows nothing when every extra is installed or the server does not report extras', async () => {
    doctorMock.mockResolvedValueOnce({ ok: true, checks: HEALTHY, extras: [{ name: 'otlp', installed: true, missing: [] }] });
    render(<DoctorPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'nova doctor' }));
    await screen.findByText('ready');
    expect(screen.queryByRole('region', { name: 'Local troubleshooting' })).not.toBeInTheDocument();

    doctorMock.mockResolvedValueOnce({ ok: true, checks: HEALTHY, extras: [] });
    fireEvent.click(screen.getByRole('button', { name: 'nova doctor' }));
    await screen.findByText('ready');
    expect(screen.queryByRole('region', { name: 'Local troubleshooting' })).not.toBeInTheDocument();
  });
});

describe('support handoff focus (#312)', () => {
  it('takes focus when a user-started doctor run produces it, and Escape returns focus to the trigger', async () => {
    doctorMock.mockResolvedValue({ checks: [{ name: 'registry', ok: false, detail: 'unavailable' }] });
    render(<DoctorPanel />);
    const trigger = screen.getByRole('button', { name: 'nova doctor' });
    trigger.focus();
    fireEvent.click(trigger);
    const heading = await screen.findByRole('heading', { name: 'Troubleshoot locally' });
    await waitFor(() => expect(heading).toHaveFocus());

    const copy = screen.getByRole('button', { name: 'Copy nova doctor --troubleshoot' });
    copy.focus();
    fireEvent.keyDown(copy, { key: 'Escape' });
    expect(screen.getByRole('button', { name: 'nova doctor' })).toHaveFocus();
    // The guidance stays on screen; Escape only moves focus.
    expect(screen.getByRole('region', { name: 'Local troubleshooting' })).toBeInTheDocument();
  });

  it('keeps focus on the trigger and announces the result when every check is ok', async () => {
    doctorMock.mockResolvedValue({ ok: true, checks: [{ name: 'registry', ok: true, detail: 'ready' }] });
    render(<DoctorPanel />);
    const trigger = screen.getByRole('button', { name: 'nova doctor' });
    trigger.focus();
    fireEvent.click(trigger);
    expect(screen.getByText('Running diagnostics.')).toHaveAttribute('aria-live', 'polite');
    expect(await screen.findByText('Diagnostics finished: 1 of 1 checks ok.')).toHaveAttribute('aria-live', 'polite');
    expect(screen.getByRole('button', { name: 'nova doctor' })).toHaveFocus();
  });

  it('does not take focus or offer Escape unless the caller asks', () => {
    render(<SupportHandoff context="health" />);
    expect(screen.getByRole('heading', { name: 'Troubleshoot locally' })).not.toHaveFocus();
    expect(screen.queryByText(/Press Escape/)).not.toBeInTheDocument();
  });
});

/**
 * The KG tab runs three read-only analyses of one run's lineage on routes the server
 * already had: the anomaly scan (`nova kg detect`), the attack path
 * (`nova kg attack-path`) and the blast radius (`nova kg blast-radius`).
 */
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const kgDetect = vi.fn();
const kgAttackPath = vi.fn();
const kgBlastRadius = vi.fn();

vi.mock('@/lib/api', async (orig) => {
  const real = await orig<typeof import('@/lib/api')>();
  return {
    ...real,
    api: {
      ...real.api,
      kgDetect: (...a: unknown[]) => kgDetect(...a),
      kgAttackPath: (...a: unknown[]) => kgAttackPath(...a),
      kgBlastRadius: (...a: unknown[]) => kgBlastRadius(...a),
    },
  };
});

import parity from '@/components/dashboard/commands/commandParity.json';
import { buildCommandString, COMMANDS } from '@/components/dashboard/commands/commandRegistry';
import LineageAnalysisPanel, {
  attackPathCommand,
  blastRadiusCommand,
  detectCommand,
} from '@/components/dashboard/tabs/kg/LineageAnalysisPanel';
import { ServeApiError } from '@/lib/api';

beforeEach(() => {
  kgDetect.mockReset();
  kgAttackPath.mockReset();
  kgBlastRadius.mockReset();
});
afterEach(cleanup);

const type = (label: string | RegExp, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
const choose = (name: string) => fireEvent.click(screen.getByRole('radio', { name }));
const press = (name: string) => fireEvent.click(screen.getByRole('button', { name }));

const finding = (over: Record<string, unknown> = {}) => ({
  finding_id: '01F',
  subject_ref: 'spkg:edge:run:a->tool:bash',
  score: 4.218765,
  method: 'structural_outlier',
  detector_id: 'spkg-structural-v0',
  explanation: { attack_technique_id: 'T1059.004', rationale: 'Edge is a structural outlier.' },
  ...over,
});

describe('anomaly scan', () => {
  it('is the first analysis, and Scan is off until a run is named', () => {
    render(<LineageAnalysisPanel runIds={['run-1']} />);
    expect(screen.getByRole('heading', { name: "Analyse a run's lineage" })).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: 'Anomaly scan' })).toBeChecked();
    expect(screen.getByRole('button', { name: 'Scan' })).toBeDisabled();
    type('Run', 'run-1');
    expect(screen.getByRole('button', { name: 'Scan' })).toBeEnabled();
  });

  it('sends the run and the number of findings, and lists each finding with its technique and reason', async () => {
    kgDetect.mockResolvedValue({
      ok: true,
      count: 2,
      capsule_path: 'run-1',
      findings: [finding(), finding({ finding_id: '01G', subject_ref: 'spkg:edge:run:a->dataset:d', score: 1.5 })],
    });
    render(<LineageAnalysisPanel runIds={[]} />);
    type('Run', ' run-1 ');
    type('Findings to show', '2');
    press('Scan');
    await waitFor(() => expect(kgDetect).toHaveBeenCalledWith('run-1', 2));
    expect(await screen.findByText('2 unusual edges, the most unusual first.')).toBeInTheDocument();
    const table = screen.getByRole('table', { name: 'Unusual edges of run-1' });
    expect(within(table).getAllByRole('columnheader').map((h) => h.textContent)).toEqual([
      'Edge',
      'Score',
      'ATT&CK technique',
      'Why',
    ]);
    const first = within(table).getAllByRole('row')[1]!;
    expect(within(first).getAllByRole('cell').map((c) => c.textContent)).toEqual([
      'run:a->tool:bash',
      '4.219',
      'T1059.004',
      'Edge is a structural outlier.',
    ]);
  });

  it('says so when the run has no lineage edges to scan', async () => {
    kgDetect.mockResolvedValue({ ok: true, count: 0, findings: [], capsule_path: 'run-1' });
    render(<LineageAnalysisPanel runIds={[]} />);
    type('Run', 'run-1');
    press('Scan');
    expect(await screen.findByText('This run has no lineage edges, so there is nothing to scan.')).toBeInTheDocument();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
  });

  it('keeps the number of findings between 1 and 50', async () => {
    kgDetect.mockResolvedValue({ ok: true, count: 0, findings: [], capsule_path: 'run-1' });
    render(<LineageAnalysisPanel runIds={[]} />);
    type('Run', 'run-1');
    type('Findings to show', '0');
    expect(screen.getByRole('button', { name: 'Scan' })).toBeDisabled();
    type('Findings to show', '51');
    expect(screen.getByRole('button', { name: 'Scan' })).toBeDisabled();
    type('Findings to show', '50');
    expect(screen.getByRole('button', { name: 'Scan' })).toBeEnabled();
  });
});

describe('attack path', () => {
  const fill = () => {
    choose('Attack path');
    type('Run', 'run-1');
    type('From', 'run:attacker');
    type('To', 'dataset:secrets');
  };

  it('sends both entities and the depth, and says in words that a path exists', async () => {
    kgAttackPath.mockResolvedValue({
      ok: true, from_entity: 'run:attacker', to_entity: 'dataset:secrets', max_depth: 4,
      path_found: true, hops: 3, unknown_entities: [],
    });
    render(<LineageAnalysisPanel runIds={[]} />);
    fill();
    type('Greatest depth', '4');
    press('Find path');
    await waitFor(() =>
      expect(kgAttackPath).toHaveBeenCalledWith({
        capsule_path: 'run-1', from_entity: 'run:attacker', to_entity: 'dataset:secrets', max_depth: 4,
      }),
    );
    expect(await screen.findByText('A path exists: 3 hops from run:attacker to dataset:secrets.')).toBeInTheDocument();
  });

  it('writes one hop in the singular', async () => {
    kgAttackPath.mockResolvedValue({
      ok: true, from_entity: 'run:a', to_entity: 'tool:b', max_depth: 6, path_found: true, hops: 1, unknown_entities: [],
    });
    render(<LineageAnalysisPanel runIds={[]} />);
    fill();
    press('Find path');
    expect(await screen.findByText('A path exists: 1 hop from run:a to tool:b.')).toBeInTheDocument();
  });

  it('says that there is no path, and names an entity the lineage does not have', async () => {
    kgAttackPath.mockResolvedValue({
      ok: true, from_entity: 'run:attacker', to_entity: 'dataset:secrets', max_depth: 6,
      path_found: false, hops: null, unknown_entities: ['dataset:secrets'],
    });
    render(<LineageAnalysisPanel runIds={[]} />);
    fill();
    press('Find path');
    expect(
      await screen.findByText('No path from run:attacker to dataset:secrets within 6 hops.'),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Not in this run's lineage: dataset:secrets. That alone explains why there is no path."),
    ).toBeInTheDocument();
  });

  it('is off until the run and both entities are given', () => {
    render(<LineageAnalysisPanel runIds={[]} />);
    choose('Attack path');
    type('Run', 'run-1');
    type('From', 'run:attacker');
    expect(screen.getByRole('button', { name: 'Find path' })).toBeDisabled();
    type('To', 'dataset:secrets');
    expect(screen.getByRole('button', { name: 'Find path' })).toBeEnabled();
  });
});

describe('blast radius', () => {
  const fill = () => {
    choose('Blast radius');
    type('Run', 'run-1');
    type('Entity', 'model:m-1');
  };

  it('asks what the entity affects by default, and lists the entities by kind and name', async () => {
    kgBlastRadius.mockResolvedValue({
      ok: true, entity: 'model:m-1', direction: 'upstream', max_depth: 6, entity_known: true, truncated: false,
      count: 2, entities: [{ kind: 'dataset', ref: 'd-1' }, { kind: 'run', ref: 'r-9' }],
    });
    render(<LineageAnalysisPanel runIds={[]} />);
    fill();
    press('Trace');
    await waitFor(() =>
      expect(kgBlastRadius).toHaveBeenCalledWith({ capsule_path: 'run-1', entity: 'model:m-1', upstream: true, max_depth: 6 }),
    );
    expect(await screen.findByText('model:m-1 affects 2 entities.')).toBeInTheDocument();
    const table = screen.getByRole('table', { name: 'Entities that model:m-1 affects' });
    expect(within(table).getAllByRole('row').slice(1).map((r) => r.textContent)).toEqual(['datasetd-1', 'runr-9']);
  });

  it('asks where the entity comes from when that direction is chosen', async () => {
    kgBlastRadius.mockResolvedValue({
      ok: true, entity: 'model:m-1', direction: 'downstream', max_depth: 6, entity_known: true, truncated: false,
      count: 1, entities: [{ kind: 'dataset', ref: 'train-set' }],
    });
    render(<LineageAnalysisPanel runIds={[]} />);
    fill();
    choose('Where it comes from');
    press('Trace');
    await waitFor(() => expect(kgBlastRadius).toHaveBeenCalledWith(expect.objectContaining({ upstream: false })));
    expect(await screen.findByText('model:m-1 comes from 1 entity.')).toBeInTheDocument();
    expect(screen.getByRole('table', { name: 'Entities that model:m-1 comes from' })).toBeInTheDocument();
  });

  it('says when the entity is not in the lineage, and when the search was cut at its depth', async () => {
    kgBlastRadius.mockResolvedValue({
      ok: true, entity: 'model:m-1', direction: 'downstream', max_depth: 2, entity_known: false, truncated: false,
      count: 0, entities: [],
    });
    render(<LineageAnalysisPanel runIds={[]} />);
    fill();
    press('Trace');
    expect(await screen.findByText("model:m-1 is not in this run's lineage.")).toBeInTheDocument();
    cleanup();

    kgBlastRadius.mockResolvedValue({
      ok: true, entity: 'model:m-1', direction: 'downstream', max_depth: 2, entity_known: true, truncated: true,
      count: 1, entities: [{ kind: 'run', ref: 'r-1' }],
    });
    render(<LineageAnalysisPanel runIds={[]} />);
    fill();
    type('Greatest depth', '2');
    press('Trace');
    expect(await screen.findByTestId('lineage-analysis-part')).toHaveTextContent('The search stopped at depth 2. There may be more beyond it.');
  });

  it('says that the entity affects nothing when it is known and the list is empty', async () => {
    kgBlastRadius.mockResolvedValue({
      ok: true, entity: 'model:m-1', direction: 'downstream', max_depth: 6, entity_known: true, truncated: false,
      count: 0, entities: [],
    });
    render(<LineageAnalysisPanel runIds={[]} />);
    fill();
    press('Trace');
    expect(await screen.findByText('model:m-1 affects 0 entities.')).toBeInTheDocument();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
  });
});

describe('when an analysis cannot give an answer', () => {
  it('shows the missing extra with the line that installs it', async () => {
    kgAttackPath.mockResolvedValue({ ok: false, error: 'KG attack-path needs kuzu', note: 'Install novafabric[spkg].' });
    render(<LineageAnalysisPanel runIds={[]} />);
    choose('Attack path');
    type('Run', 'run-1');
    type('From', 'run:a');
    type('To', 'tool:b');
    press('Find path');
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('The server could not run this analysis.');
    expect(alert).toHaveTextContent('KG attack-path needs kuzu');
    expect(alert).toHaveTextContent('Install novafabric[spkg].');
  });

  it.each([
    [422, "entity must be 'kind:ref' (got 'model'), e.g. run:my-run", 'The server refused a value.'],
    [403, 'scope read is required', 'This token may not run this analysis.'],
    [404, 'run-1 was not found', 'The server did not find this run.'],
    [500, 'Knowledge graph query failed', 'The analysis failed on the server.'],
  ])('a %i answer has its own sentence and keeps the reason of the server', async (status, message, title) => {
    kgBlastRadius.mockRejectedValue(new ServeApiError(status, message));
    render(<LineageAnalysisPanel runIds={[]} />);
    choose('Blast radius');
    type('Run', 'run-1');
    type('Entity', 'model');
    press('Trace');
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(title);
    expect(alert).toHaveTextContent(message);
  });

  it('says that it is running, and drops the last answer when another analysis is chosen', async () => {
    let finish: (value: unknown) => void = () => {};
    kgDetect.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    render(<LineageAnalysisPanel runIds={[]} />);
    type('Run', 'run-1');
    press('Scan');
    expect(await screen.findByRole('status')).toHaveTextContent('Scanning the lineage of run-1');
    finish({ ok: true, count: 1, findings: [finding()], capsule_path: 'run-1' });
    expect(await screen.findByRole('table')).toBeInTheDocument();
    choose('Attack path');
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
  });
});

describe('an answer that arrives after the form moved on', () => {
  /** A request that stays open until the test ends it. */
  function open() {
    let finish: (value: unknown) => void = () => {};
    let fail: (reason: unknown) => void = () => {};
    const promise = new Promise((resolve, reject) => {
      finish = resolve;
      fail = reject;
    });
    return { promise, finish: (v: unknown) => act(async () => finish(v)), fail: (r: unknown) => act(async () => fail(r)) };
  }

  it('is dropped when another analysis was chosen meanwhile, and the running text goes at once', async () => {
    const request = open();
    kgDetect.mockReturnValue(request.promise);
    render(<LineageAnalysisPanel runIds={[]} />);
    type('Run', 'run-1');
    press('Scan');
    expect(await screen.findByRole('status')).toHaveTextContent('Scanning the lineage of run-1');
    choose('Attack path');
    // The scan is not what the form shows any more: it does not claim to be running.
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
    await request.finish({ ok: true, count: 1, findings: [finding()], capsule_path: 'run-1' });
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    expect(screen.queryByText(/unusual edge/)).not.toBeInTheDocument();
  });

  it('is dropped when it is a failure too: no alert under another analysis', async () => {
    const request = open();
    kgDetect.mockReturnValue(request.promise);
    render(<LineageAnalysisPanel runIds={[]} />);
    type('Run', 'run-1');
    press('Scan');
    await screen.findByRole('status');
    choose('Blast radius');
    await request.fail(new ServeApiError(500, 'boom'));
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('is dropped when the run was changed meanwhile, and the new run can be scanned at once', async () => {
    const first = open();
    kgDetect.mockReturnValueOnce(first.promise);
    kgDetect.mockResolvedValueOnce({ ok: true, count: 0, findings: [], capsule_path: 'run-2' });
    render(<LineageAnalysisPanel runIds={[]} />);
    type('Run', 'run-1');
    press('Scan');
    await screen.findByRole('status');
    type('Run', 'run-2');
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Scan' })).toBeEnabled();
    press('Scan');
    expect(await screen.findByText('This run has no lineage edges, so there is nothing to scan.')).toBeInTheDocument();
    // Run 1 answers last. Its findings are not shown as the result of run 2.
    await first.finish({ ok: true, count: 1, findings: [finding()], capsule_path: 'run-1' });
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    expect(screen.getByText('This run has no lineage edges, so there is nothing to scan.')).toBeInTheDocument();
  });

  it('is still shown when nothing changed', async () => {
    const request = open();
    kgDetect.mockReturnValue(request.promise);
    render(<LineageAnalysisPanel runIds={[]} />);
    type('Run', 'run-1');
    press('Scan');
    await screen.findByRole('status');
    await request.finish({ ok: true, count: 1, findings: [finding()], capsule_path: 'run-1' });
    expect(screen.getByRole('table', { name: 'Unusual edges of run-1' })).toBeInTheDocument();
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });
});

describe('the command each analysis stands for', () => {
  const form = (name: string) => COMMANDS.find((c) => c.name === name)!;

  it('is the line the command form writes for the same values', () => {
    expect(detectCommand('run-1', 5)).toBe(
      buildCommandString(form('nova kg detect'), { 'capsule-dir': 'run-1', top: '5' }),
    );
    expect(attackPathCommand('run 1', 'run:a', 'dataset:b c', 4)).toBe(
      buildCommandString(form('nova kg attack-path'), {
        'capsule-dir': 'run 1', from: 'run:a', to: 'dataset:b c', 'max-depth': '4',
      }),
    );
    expect(blastRadiusCommand('run-1', 'model:m', true, 6)).toBe(
      buildCommandString(form('nova kg blast-radius'), {
        'capsule-dir': 'run-1', entity: 'model:m', upstream: 'true', 'max-depth': '6',
      }),
    );
    expect(blastRadiusCommand('run-1', 'model:m', false, 6)).toBe(
      buildCommandString(form('nova kg blast-radius'), { 'capsule-dir': 'run-1', entity: 'model:m', 'max-depth': '6' }),
    );
  });

  it('says nothing about a folder: the three commands take a run id', () => {
    render(<LineageAnalysisPanel runIds={[]} />);
    expect(screen.getByText('The same analysis in a terminal, on the machine that holds the run.')).toBeTruthy();
    expect(screen.queryByText(/folder of the run/)).toBeNull();
  });

  it('keeps a run that starts with a dash a value, as the command form does', () => {
    expect(detectCommand('-run', 5)).toBe('nova kg detect --top 5 -- -run');
    expect(detectCommand('-run', 5)).toBe(
      buildCommandString(form('nova kg detect'), { 'capsule-dir': '-run', top: '5' }),
    );
  });

  it('shows a gap for a value that is still empty, never an empty quote', () => {
    expect(detectCommand('', 5)).toBe("nova kg detect '<run>' --top 5");
    expect(attackPathCommand('run-1', '', '', 6)).toBe("nova kg attack-path run-1 --from '<from>' --to '<to>' --max-depth 6");
    expect(blastRadiusCommand('', '', false, 6)).toBe("nova kg blast-radius '<run>' --entity '<entity>' --max-depth 6");
  });

  it('is shown under the form with the values typed so far', () => {
    render(<LineageAnalysisPanel runIds={[]} />);
    type('Run', 'run-1');
    expect(screen.getByTestId('analysis-command')).toHaveTextContent('nova kg detect run-1 --top 5');
    choose('Blast radius');
    type('Entity', 'model:m');
    expect(screen.getByTestId('analysis-command')).toHaveTextContent(
      'nova kg blast-radius run-1 --entity model:m --upstream --max-depth 6',
    );
    choose('Where it comes from');
    expect(screen.getByTestId('analysis-command')).toHaveTextContent(
      'nova kg blast-radius run-1 --entity model:m --max-depth 6',
    );
  });
});

describe('commandParity.json', () => {
  const entries = parity as Record<string, { status: string; tab?: string; api?: string; limited?: string }>;

  it.each([
    ['nova kg detect', '/api/kg/detect'],
    ['nova kg attack-path', '/api/kg/attack-path'],
    ['nova kg blast-radius', '/api/kg/blast-radius'],
  ])('%s is a panel of the KG tab on its route', (command, route) => {
    expect(entries[command]).toMatchObject({ status: 'real-panel', tab: 'kg', api: route });
  });

  it('says what the panels do less than their commands', () => {
    expect(entries['nova kg detect']!.limited).toContain('--baseline');
    for (const command of ['nova kg detect', 'nova kg attack-path', 'nova kg blast-radius']) {
      expect(entries[command]!.limited, command).toContain('run id');
    }
  });
});

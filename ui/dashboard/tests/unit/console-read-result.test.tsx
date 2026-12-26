/**
 * A read command that the server can run shows its result in the Commands tab.
 * These tests cover the three parts that do not need a server: the shape a result
 * is shown in, the sentence for each way a run can end, and the parameters a form
 * sends.
 */
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  FAILURE_TEXT,
  READ_OPERATIONS,
  outcomeOfError,
  readOperationOf,
  readParams,
  runConsoleRead,
  type ConsoleReadAnswer,
  type ReadFailure,
  type ReadOutcome,
} from '@/components/dashboard/commands/consoleRead';
import { COMMANDS } from '@/components/dashboard/commands/commandRegistry';
import { cellText, resultShape, resultSummary } from '@/components/dashboard/commands/resultShape';
import ResultView from '@/components/dashboard/commands/ResultView';
import { ServeApiError, ServeTimeoutError } from '@/lib/api';

// The result table is the shared virtual DataTable: jsdom has no layout, so give a row a height.
beforeEach(() => {
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(560);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const command = (name: string) => {
  const found = COMMANDS.find((c) => c.name === name);
  if (!found) throw new Error(`no form for ${name}`);
  return found;
};

const done = (result: unknown, extra: Partial<ConsoleReadAnswer> = {}): ReadOutcome => ({
  state: 'done',
  seconds: 0.21,
  answer: { operation: 'label.list', result, truncated: false, warnings: [], ...extra },
});

describe('resultShape', () => {
  it('shows a list of records as a table whose columns are every key, in first-seen order', () => {
    const shape = resultShape([
      { name: 'prod', version: 3 },
      { name: 'canary', version: 4, moved_by: 'ada' },
    ]);
    expect(shape).toEqual({
      kind: 'table',
      columns: ['name', 'version', 'moved_by'],
      rows: [
        { name: 'prod', version: 3 },
        { name: 'canary', version: 4, moved_by: 'ada' },
      ],
    });
    expect(resultSummary(shape)).toBe('2 rows');
    expect(resultSummary(resultShape([{ a: 1 }]))).toBe('1 row');
  });

  it('shows a list of plain values as a list', () => {
    expect(resultShape(['a', 'b', 3])).toEqual({ kind: 'list', items: ['a', 'b', 3] });
    expect(resultSummary(resultShape(['a', 'b', 3]))).toBe('3 items');
  });

  it('shows one record as its fields', () => {
    const shape = resultShape({ model_id: 'm-1', input_per_mtok: 3, source: 'user' });
    expect(shape).toEqual({
      kind: 'record',
      entries: [
        ['model_id', 'm-1'],
        ['input_per_mtok', 3],
        ['source', 'user'],
      ],
    });
    expect(resultSummary(shape)).toBe('3 fields');
  });

  it.each([
    ['ok', true],
    ['valid', false],
    ['verified', true],
    ['passed', false],
  ])('reads a record with the boolean "%s" as a verdict', (key, value) => {
    const shape = resultShape({ [key]: value, reasons: ['seal does not match'], checked: 4 });
    expect(shape).toEqual({
      kind: 'verdict',
      passed: value,
      reasons: ['seal does not match'],
      entries: [['checked', 4]],
    });
    expect(resultSummary(shape)).toBe(value ? 'Passed' : 'Failed');
  });

  it('takes the reasons of a verdict from errors, failures or problems too, and only when they are text', () => {
    expect(resultShape({ ok: false, errors: ['a', 'b'] })).toMatchObject({ reasons: ['a', 'b'], entries: [] });
    expect(resultShape({ ok: false, failures: ['c'] })).toMatchObject({ reasons: ['c'] });
    expect(resultShape({ ok: false, problems: ['d'] })).toMatchObject({ reasons: ['d'] });
    // A list that is not text stays a field, so nothing is dropped.
    expect(resultShape({ ok: false, errors: [{ code: 1 }] })).toMatchObject({
      reasons: [],
      entries: [['errors', [{ code: 1 }]]],
    });
  });

  it('says empty for an empty list, an empty record and null', () => {
    for (const nothing of [[], {}, null]) {
      expect(resultShape(nothing)).toEqual({ kind: 'empty' });
    }
    expect(resultSummary({ kind: 'empty' })).toBe('Nothing found');
  });

  it('keeps anything else as JSON: a mixed list and a bare value', () => {
    expect(resultShape([{ a: 1 }, 'b'])).toEqual({ kind: 'json' });
    expect(resultShape('plain text')).toEqual({ kind: 'json' });
    expect(resultShape(42)).toEqual({ kind: 'json' });
    expect(resultSummary({ kind: 'json' })).toBe('');
  });

  it('writes a cell as text: values as they are, nothing as empty, a nested value as JSON', () => {
    expect(cellText('prod')).toBe('prod');
    expect(cellText(3)).toBe('3');
    expect(cellText(false)).toBe('false');
    expect(cellText(null)).toBe('');
    expect(cellText(undefined)).toBe('');
    expect(cellText({ a: [1, 2] })).toBe('{"a":[1,2]}');
  });
});

describe('readOperationOf and readParams', () => {
  it('names the route and the capability of a command from its words', () => {
    expect(readOperationOf('nova label get')).toEqual({
      slug: 'label-get',
      path: '/api/console/read/label-get',
      capability: 'console_read_label_get',
    });
    expect(readOperationOf('nova eval score config list')).toEqual({
      slug: 'eval-score-config-list',
      path: '/api/console/read/eval-score-config-list',
      capability: 'console_read_eval_score_config_list',
    });
  });

  it('sends only the parameters the operation takes, under the server name', () => {
    const cmd = command('nova pricing show');
    const values = { 'model-id': ' m-1 ', at: '2026-12-01', 'pricing-catalog': '/etc/prices.yaml', json: 'true' };
    // A path option and --json are not parameters of the operation: they never leave the browser.
    expect(readParams(cmd, values, { model_id: 'model-id', at: 'at' })).toEqual({ model_id: 'm-1', at: '2026-12-01' });
  });

  it('sends a set switch as true under the server name, which is not the name of the flag', () => {
    const cmd = command('nova eval score config list');
    expect(cmd.fields.find((f) => f.key === 'all')?.type).toBe('toggle');
    expect(readParams(cmd, { all: 'true' }, { all_versions: 'all' })).toEqual({ all_versions: true });
    expect(readParams(cmd, { all: '' }, { all_versions: 'all' })).toEqual({});
  });

  it('leaves an empty optional value out, and a parameter whose field the form does not have', () => {
    const cmd = command('nova label history');
    expect(readParams(cmd, { asset: 'model:m', label: '  ' }, { asset: 'asset', label: 'label' })).toEqual({
      asset: 'model:m',
    });
    expect(readParams(cmd, { asset: 'model:m' }, { asset: 'asset', nothing: 'no-such-field' })).toEqual({
      asset: 'model:m',
    });
  });
});

describe('READ_OPERATIONS, the table of commands the server can run', () => {
  const entries = Object.entries(READ_OPERATIONS);

  it('holds every operation of the server', () => {
    expect(entries).toHaveLength(66);
  });

  it.each(entries)('%s: a form exists and the slug is the one the server derives', (name, entry) => {
    expect(command(name).name).toBe(name);
    expect(entry.slug).toBe(readOperationOf(name).slug);
  });

  it.each(entries)('%s: every named field is in the form, once', (name, entry) => {
    const keys = command(name).fields.map((f) => f.key);
    const named = [...Object.values(entry.params), ...Object.keys(entry.sameAsCli)];
    expect(named.filter((key) => !keys.includes(key))).toEqual([]);
    expect(new Set(Object.values(entry.params)).size).toBe(Object.values(entry.params).length);
  });

  it.each(entries)('%s: every required field of the form is a parameter, so a run never lacks one', (name, entry) => {
    const required = command(name).fields.filter((f) => f.required).map((f) => f.key);
    expect(required.filter((key) => !Object.values(entry.params).includes(key))).toEqual([]);
  });

  // Their one argument is a path in a terminal. Here it takes a run id, which the server
  // resolves; a path in it is refused.
  const RUN_ID_FOR_A_PATH: Record<string, string> = {
    'nova aibom validate': 'bom-file',
    'nova energy verify': 'capsule-dir',
    'nova media list': 'capsule-dir',
  };

  it.each(entries)('%s: no parameter is taken from a field that holds a file or folder path', (name, entry) => {
    const pathLike = /(dir|path|file|catalog|out|output)$/;
    const taken = Object.entries(entry.params).filter(
      ([param, key]) => !(param === 'run_id' && RUN_ID_FOR_A_PATH[name] === key),
    );
    expect(taken.map(([, key]) => key).filter((key) => pathLike.test(key))).toEqual([]);
  });
});

describe('outcomeOfError', () => {
  const cases: [string, unknown, ReadFailure][] = [
    ['401', new ServeApiError(401, 'token refused'), 'denied'],
    ['403', new ServeApiError(403, 'scope read is required'), 'denied'],
    ['404 with the server reason', new ServeApiError(404, 'no label prod on model:m'), 'not-found'],
    ['404 of a route that is not mounted', new ServeApiError(404, 'Not Found'), 'unavailable'],
    ['405', new ServeApiError(405, 'Method Not Allowed'), 'unavailable'],
    ['413', new ServeApiError(413, 'label.list: the result is over 4194304 bytes'), 'too-large'],
    ['422', new ServeApiError(422, 'asset: a path is not an asset name'), 'refused'],
    ['429', new ServeApiError(429, '4 console reads are in progress; try again'), 'busy'],
    ['504', new ServeApiError(504, 'label.list did not finish within 10 seconds'), 'timed-out'],
    ['no answer in time', new ServeTimeoutError(), 'timed-out'],
    ['500', new ServeApiError(500, 'the read operation label.list failed'), 'error'],
    ['a network failure', new TypeError('Failed to fetch'), 'error'],
  ];

  it.each(cases)('%s', (_name, error, state) => {
    expect(outcomeOfError(error).state).toBe(state);
  });

  it('keeps the server reason where the server gives one, and not the stock text of a missing route', () => {
    expect(outcomeOfError(new ServeApiError(422, 'asset: a path is not an asset name'))).toEqual({
      state: 'refused',
      message: 'asset: a path is not an asset name',
    });
    expect(outcomeOfError(new ServeApiError(404, 'Not Found'))).toEqual({ state: 'unavailable', message: '' });
  });

  it('reads a cancelled request as cancelled, not as a failure', () => {
    expect(outcomeOfError(new DOMException('The user aborted a request.', 'AbortError'))).toEqual({ state: 'cancelled' });
  });

  it('has a title and a next step for every way to fail', () => {
    const states: ReadFailure[] = ['denied', 'not-found', 'refused', 'too-large', 'busy', 'timed-out', 'unavailable', 'error'];
    for (const state of states) {
      expect(FAILURE_TEXT[state].title.length, state).toBeGreaterThan(10);
      expect(FAILURE_TEXT[state].next.length, state).toBeGreaterThan(10);
    }
    expect(new Set(states.map((s) => FAILURE_TEXT[s].title)).size).toBe(states.length);
  });
});

describe('runConsoleRead', () => {
  it('posts the parameters to the operation and reports the answer with its time', async () => {
    const answer: ConsoleReadAnswer = { operation: 'label.list', result: [{ name: 'prod' }], truncated: false, warnings: [] };
    const post = vi.fn().mockResolvedValue(answer);
    const clock = [1000, 1250];
    const outcome = await runConsoleRead('label-list', { asset: 'model:m' }, undefined, { post, now: () => clock.shift()! });
    expect(post).toHaveBeenCalledWith('label-list', { asset: 'model:m' }, undefined);
    expect(outcome).toEqual({ state: 'done', answer, seconds: 0.25 });
  });

  it('turns a refusal into its outcome instead of throwing', async () => {
    const post = vi.fn().mockRejectedValue(new ServeApiError(429, 'busy'));
    await expect(runConsoleRead('label-list', {}, undefined, { post, now: () => 0 })).resolves.toEqual({
      state: 'busy',
      message: 'busy',
    });
  });
});

describe('ResultView', () => {
  it('shows nothing before the first run', () => {
    const { container } = render(<ResultView outcome={null} command="nova label list" onCancel={() => {}} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('says that the command is running and offers Cancel', () => {
    const onCancel = vi.fn();
    render(<ResultView outcome={{ state: 'loading' }} command="nova label list" onCancel={onCancel} />);
    expect(screen.getByRole('status')).toHaveTextContent('Running nova label list on the server');
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(onCancel).toHaveBeenCalledTimes(1);
  });

  it('shows a list as a table with its row count and time, and moves the focus to the heading', () => {
    render(
      <ResultView
        outcome={done([
          { name: 'prod', version: 3, moved: { by: 'ada' } },
          { name: 'canary', version: 4 },
        ])}
        command="nova label list"
        onCancel={() => {}}
      />,
    );
    const heading = screen.getByRole('heading', { name: 'Result' });
    expect(heading).toHaveFocus();
    expect(screen.getByText('2 rows, in 0.2 s')).toBeInTheDocument();
    const table = screen.getByRole('table', { name: 'Result of nova label list' });
    expect(within(table).getAllByRole('columnheader').map((h) => h.textContent)).toEqual(['name', 'version', 'moved']);
    const rows = within(table).getAllByRole('row');
    expect(rows).toHaveLength(3);
    expect(within(rows[1]!).getAllByRole('cell').map((c) => c.textContent)).toEqual(['prod', '3', '{"by":"ada"}']);
    // A missing value is an empty cell, not the word "undefined".
    expect(within(rows[2]!).getAllByRole('cell').map((c) => c.textContent)).toEqual(['canary', '4', '']);
  });

  it('uses the shared table: virtual rows, and every value of a long cell in its title', () => {
    const digest = `sha256:${'ab'.repeat(32)}`;
    render(
      <ResultView
        outcome={done(Array.from({ length: 500 }, (_, i) => ({ n: i, digest })))}
        command="nova label history"
        onCancel={() => {}}
      />,
    );
    const table = screen.getByRole('table', { name: 'Result of nova label history' });
    expect(table).toHaveAttribute('aria-rowcount', '501');
    // Only the rows in view are in the page.
    expect(within(table).getAllByRole('row').length).toBeLessThan(100);
    expect(within(table).getAllByTitle(digest).length).toBeGreaterThan(0);
  });

  it('switches to the raw JSON and back', () => {
    render(<ResultView outcome={done([{ name: 'prod' }])} command="nova label list" onCancel={() => {}} />);
    fireEvent.click(screen.getByRole('radio', { name: 'JSON' }));
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    expect(screen.getByTestId('result-json')).toHaveTextContent('"name": "prod"');
    fireEvent.click(screen.getByRole('radio', { name: 'Table' }));
    expect(screen.getByRole('table')).toBeInTheDocument();
  });

  it('shows one record as fields', () => {
    render(<ResultView outcome={done({ model_id: 'm-1', input_per_mtok: 3 })} command="nova pricing show" onCancel={() => {}} />);
    expect(screen.getByText('2 fields, in 0.2 s')).toBeInTheDocument();
    expect(screen.getByText('model_id').tagName).toBe('DT');
    expect(screen.getByText('m-1').tagName).toBe('DD');
  });

  it('shows a failed verdict in words, with its reasons and the other fields', () => {
    render(
      <ResultView
        outcome={done({ ok: false, reasons: ['seal does not match', 'chain is cut'], checked: 4 })}
        command="nova trust-path verify"
        onCancel={() => {}}
      />,
    );
    const verdict = screen.getByTestId('result-verdict');
    expect(verdict).toHaveTextContent('Failed');
    expect(within(verdict).getAllByRole('listitem').map((li) => li.textContent)).toEqual([
      'seal does not match',
      'chain is cut',
    ]);
    expect(screen.getByText('checked').tagName).toBe('DT');
  });

  it('shows a passed verdict in words', () => {
    render(<ResultView outcome={done({ verified: true })} command="nova consent verify" onCancel={() => {}} />);
    expect(screen.getByTestId('result-verdict')).toHaveTextContent('Passed');
  });

  it('shows a result it does not understand as JSON and never drops it', () => {
    render(<ResultView outcome={done([{ a: 1 }, 'b'])} command="nova search" onCancel={() => {}} />);
    expect(screen.getByTestId('result-json')).toHaveTextContent('"a": 1');
    expect(screen.queryByRole('radiogroup')).not.toBeInTheDocument();
  });

  it('says that the command ran and found nothing', () => {
    render(<ResultView outcome={done([])} command="nova label list" onCancel={() => {}} />);
    expect(screen.getByText('nova label list ran and found nothing.')).toBeInTheDocument();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
  });

  it('says when the server cut the result, and shows its warnings', () => {
    render(
      <ResultView
        outcome={done([{ name: 'a' }], { truncated: true, warnings: ['2 session files could not be read.'] })}
        command="nova session list"
        onCancel={() => {}}
      />,
    );
    expect(screen.getByText(/The server cut this result/)).toHaveTextContent(
      'The server cut this result. It is not complete. Run the command in a terminal for all of it.',
    );
    expect(screen.getByText('2 session files could not be read.')).toBeInTheDocument();
  });

  const failures: [ReadFailure, string][] = [
    ['denied', 'scope read is required'],
    ['not-found', 'no label prod on model:m'],
    ['refused', 'asset: a path is not an asset name'],
    ['too-large', 'the result is over 4194304 bytes'],
    ['busy', '4 console reads are in progress; try again'],
    ['timed-out', 'label.list did not finish within 10 seconds'],
    ['unavailable', ''],
    ['error', 'the read operation label.list failed'],
  ];

  it.each(failures)('says what happened and what to do next when a run ends as %s', (state, message) => {
    render(<ResultView outcome={{ state, message }} command="nova label list" onCancel={() => {}} />);
    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent(FAILURE_TEXT[state].title);
    expect(alert).toHaveTextContent(FAILURE_TEXT[state].next);
    if (message) expect(alert).toHaveTextContent(message);
    expect(screen.getByRole('heading', { name: 'Result' })).toHaveFocus();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
  });

  it('says that a cancelled run was cancelled and shows no result', () => {
    render(<ResultView outcome={{ state: 'cancelled' }} command="nova label list" onCancel={() => {}} />);
    expect(screen.getByText('Cancelled. Nothing is shown.')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});

/** What `nova consent verify --json` and `nova hitl context verify --json` answer, through the server. */
const consentRecord = (status: string, verdicts: unknown[], defects: unknown[] = []) => ({
  status,
  verdicts,
  defects,
  manifest_digest: 'sha256:abc',
  notice: 'Record-only: it does not assert that the consent is legally valid.',
});
const receipt = (index: number, extra: Record<string, unknown> = {}) => ({
  index,
  consent_id: `c-${index}`,
  digest_matches: true,
  turn_resolves: null,
  duplicate_id: false,
  withdrawn: false,
  ok: true,
  ...extra,
});

describe('the result of a verify command', () => {
  const show = (result: unknown) =>
    render(<ResultView outcome={done(result)} command="nova consent verify" onCancel={() => {}} />);
  const verdict = () => screen.getByTestId('result-verdict');

  it('passes an intact record, lists what was checked, and keeps the other fields', () => {
    show(consentRecord('ok', [receipt(0), receipt(1, { turn_resolves: true })]));
    expect(verdict()).toHaveTextContent('Passed');
    const table = screen.getByRole('table', { name: 'Checked by nova consent verify' });
    const rows = within(table).getAllByRole('row');
    expect(rows).toHaveLength(3);
    // A check that was not made is said so, never left blank as if it were nothing.
    expect(rows[1]).toHaveTextContent('unchecked');
    expect(screen.getByText('manifest_digest').tagName).toBe('DT');
    expect(screen.getByText(/does not assert that the consent is legally valid/)).toBeInTheDocument();
  });

  it('fails a defective record and says why, for each entry and each defect', () => {
    show(
      consentRecord(
        'defective',
        [receipt(0, { digest_matches: false, duplicate_id: true, ok: false })],
        [
          { index: 1, error: 'receipt_digest is missing' },
          { index: -1, error: 'consent is not a list' },
        ],
      ),
    );
    expect(verdict()).toHaveTextContent('Failed');
    expect(within(verdict()).getAllByRole('listitem').map((li) => li.textContent)).toEqual([
      'entry 1: receipt_digest is missing',
      'list: consent is not a list',
      'entry 0: digest_matches is false, duplicate_id is true',
    ]);
  });

  it('names the failed checks of a decision context and its repeated turn ids', () => {
    show({
      status: 'defective',
      verdicts: [
        {
          index: 2,
          root_matches: false,
          turn_resolves: true,
          duplicate_for_turn: false,
          shown_before_decision: null,
          decider_is_turn_author: false,
          ok: false,
        },
      ],
      defects: [],
      duplicate_turn_ids: ['t-4'],
      notice: 'Record-only.',
    });
    expect(within(verdict()).getAllByRole('listitem').map((li) => li.textContent)).toEqual([
      'entry 2: root_matches is false, decider_is_turn_author is false',
      'turn ids used more than once: t-4',
    ]);
  });

  it('says there was nothing to check, which is neither a pass nor a failure', () => {
    show(consentRecord('empty', []));
    expect(verdict()).toHaveTextContent('Nothing to check');
    expect(verdict()).not.toHaveTextContent(/Passed|Failed/);
    expect(screen.getByText('Nothing to check, in 0.2 s')).toBeInTheDocument();
  });

  it.each([
    ['an entry that is not ok', consentRecord('ok', [receipt(0, { ok: false })])],
    ['an entry that does not say it is ok', consentRecord('ok', [{ index: 0 }])],
    ['a defect', consentRecord('ok', [receipt(0)], [{ index: 1, error: 'broken' }])],
    ['a repeated turn id', { ...consentRecord('ok', [receipt(0)]), duplicate_turn_ids: ['t-1'] }],
    ['"empty" with something stored', consentRecord('empty', [receipt(0)])],
  ])('never passes a record that says ok but holds %s', (_why, record) => {
    show(record);
    expect(verdict()).toHaveTextContent('Failed');
  });

  it.each([
    ['a status it does not know', consentRecord('partial', [receipt(0)])],
    ['a defect with more than an index and an error', consentRecord('defective', [], [{ index: 0, error: 'x', hint: 'y' }])],
    ['verdicts that are not records', consentRecord('ok', ['a'])],
  ])('shows a record with %s as its fields, with no pass or fail', (_why, record) => {
    expect(resultShape(record).kind).toBe('record');
  });
});

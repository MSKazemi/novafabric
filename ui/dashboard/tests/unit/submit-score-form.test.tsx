/**
 * Score submission (`nova score submit`) through `POST /api/runs/{run_id}/scores`.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import SubmitScoreForm from '@/components/dashboard/tabs/eval/SubmitScoreForm';
import { ToastProvider } from '@/lib/ToastContext';

const mock = vi.hoisted(() => ({ submitScore: vi.fn() }));
vi.mock('@/lib/api', () => ({
  api: mock,
  ServeApiError: class ServeApiError extends Error {},
}));

const DIGEST = `sha256:${'a'.repeat(64)}`;

const set = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

function fill(valueType = 'numeric', value = '0.5') {
  set('Run ID', 'R1');
  set('Metric name', 'accuracy');
  set('Value type', valueType);
  set('Value', value);
  set('Source', 'human');
  set('Evaluator ID', 'reviewer-a');
  set('Subject digest', DIGEST);
  set('Eval card digest', DIGEST);
}

const submit = () => screen.getByRole('button', { name: 'Submit score' });
const confirm = () => fireEvent.click(screen.getByRole('button', { name: 'Append score' }));

beforeEach(() => { mock.submitScore.mockReset(); });

const mount = () => render(<ToastProvider><SubmitScoreForm /></ToastProvider>);

describe('SubmitScoreForm', () => {
  it('starts empty, with no default source, and cannot submit', () => {
    mount();
    expect(screen.getByLabelText('Source')).toHaveValue('');
    expect(submit()).toBeDisabled();
  });

  it('refuses a numeric value that is not a number', () => {
    mount();
    fill('numeric', 'high');
    expect(submit()).toBeDisabled();
  });

  it('asks before appending, then posts the typed value and shows the record', async () => {
    mock.submitScore.mockResolvedValue({
      score: { score_id: '01SCORE', name: 'accuracy', value: false },
      idempotent_replay: false,
      config_bound: true,
    });
    mount();
    fill('boolean', 'false');
    fireEvent.click(submit());
    expect(mock.submitScore).not.toHaveBeenCalled();
    confirm();

    expect(await screen.findByText('01SCORE')).toBeInTheDocument();
    expect(screen.getByText(/Appended to run R1/)).toBeInTheDocument();
    expect(mock.submitScore).toHaveBeenCalledWith('R1', {
      name: 'accuracy', value: false, value_type: 'boolean', source: 'human',
      evaluator_id: 'reviewer-a', subject: DIGEST, subject_kind: 'span', eval_card_digest: DIGEST,
    });
  });

  it('sends a numeric value and the optional ids, and says when it was a replay', async () => {
    mock.submitScore.mockResolvedValue({
      score: { score_id: '01ARZ3NDEKTSV4RRFFQ69G5FAV' }, idempotent_replay: true, config_bound: false,
    });
    mount();
    fill();
    set('Score ID (optional)', '01ARZ3NDEKTSV4RRFFQ69G5FAV');
    set('Supersedes (optional)', '01ARZ3NDEKTSV4RRFFQ69G5FAA');
    fireEvent.click(submit());
    confirm();
    expect(await screen.findByText(/Already recorded on run R1/)).toBeInTheDocument();
    expect(mock.submitScore.mock.calls[0][1]).toMatchObject({
      value: 0.5,
      score_id: '01ARZ3NDEKTSV4RRFFQ69G5FAV',
      supersedes: '01ARZ3NDEKTSV4RRFFQ69G5FAA',
    });
  });

  it('shows the server refusal and no record', async () => {
    mock.submitScore.mockRejectedValue(new Error('requires operate scope'));
    mount();
    fill();
    fireEvent.click(submit());
    confirm();
    expect((await screen.findAllByRole('alert'))[0]).toHaveTextContent('requires operate scope');
    expect(screen.queryByText(/Appended to run/)).not.toBeInTheDocument();
  });
});

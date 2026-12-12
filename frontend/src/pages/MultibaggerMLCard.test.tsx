import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { MultibaggerMLCard } from './MultibaggerMLCard';

const mockApi = vi.hoisted(() => vi.fn());
vi.mock('../api', () => ({ apiRequest: mockApi }));
afterEach(() => { cleanup(); mockApi.mockReset(); });

// TEST DATA: hand-made responses shaped like GET /research/multibagger-ml.
const base = { version: 'multibagger-ml-0.1.0', label: { multiple: 3, horizon_years: 3 }, items: [], disclaimer: 'Hypothetical research in learning mode.' };

describe('ML multibagger scanner card', () => {
  it('says plainly when it is not trained and why', async () => {
    mockApi.mockResolvedValue({ ...base, state: 'not_trained', reason: 'No trained model yet. It needs company statements going back 10+ years.' });
    render(<MultibaggerMLCard />);
    expect(await screen.findByText('Not trained yet')).toBeTruthy();
    expect(screen.getByText(/needs company statements going back 10\+ years/)).toBeTruthy();
    expect(screen.queryByRole('table')).toBeNull();
  });

  it('shows the test years, every check and the scores of a trained model', async () => {
    mockApi.mockResolvedValue({
      ...base, state: 'learning',
      validation: { test_cohorts: 2, mean_auc: 0.61, mean_lift: 1.4, mean_baseline_lift: 1.2, mean_base_rate: 0.05, passed: false,
        checks: { enough_cohorts: false, auc: true, lift: false, lift_consistency: true, beats_baseline: true, wipeouts: true } },
      cohorts: [{ t0: '2015-07-01', n: 400, positives: 20, base_rate: 0.05, auc: 0.6, top_hit_rate: 0.08, lift: 1.6, baseline_lift: 1.1 }],
      items: [{ symbol: 'ABC', probability: 0.12, percentile: 100, mcap_cr: 850.5, drivers: ['Free cash flow yield'], missing_share: 0.1 }], scored: 140, as_of: '2026-12-11',
    });
    render(<MultibaggerMLCard />);
    expect(await screen.findByText('Learning: did not pass its test, used nowhere')).toBeTruthy();
    expect(screen.getByText('Fail: Enough test years')).toBeTruthy();
    expect(screen.getByRole('table', { name: 'Test years' })).toBeTruthy();
    expect(screen.getByRole('table', { name: 'ML multibagger scores' }).textContent).toContain('Free cash flow yield');
  });

  it('renders nothing for an unrelated response', async () => {
    mockApi.mockResolvedValue({ items: [] });
    const { container } = render(<MultibaggerMLCard />);
    await Promise.resolve();
    expect(container.innerHTML).toBe('');
  });
});

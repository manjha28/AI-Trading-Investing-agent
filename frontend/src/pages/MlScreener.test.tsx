import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { MlScreener, clearMlScreenerCache } from './MlScreener';

const mockApi = vi.hoisted(() => vi.fn());
vi.mock('../api', () => ({ apiRequest: mockApi }));
beforeEach(() => { clearMlScreenerCache(); });
afterEach(() => { cleanup(); mockApi.mockReset(); });

const response = (weighting = 'equal') => ({
  enabled: true, as_of: '2026-12-11', model_version: 'ml-screener-0.1.0', weighting, weighting_version: `${weighting}-v1`,
  data_variant: 'full', universe_count: 400, researched_count: 2,
  disclaimer: 'Decision support, not investment advice.',
  methodology_note: 'This ranks today’s already-researched stocks against each other on the same lenses used elsewhere in Research - it does not predict returns and is not a buy signal.',
  items: [
    { symbol: 'ALPHA', instrument_id: 'id1', rank: 1, composite_score: 1.8, coverage: 1.0,
      lens_breakdown: { fundamental: { raw_score: 80, zscore: 1.2, weight_used: 0.2 }, technical: { raw_score: 70, zscore: 0.9, weight_used: 0.2 } },
      archetype: null, brief_created_at: '2026-12-11T08:00:00Z' },
    { symbol: 'BETA', instrument_id: 'id2', rank: 2, composite_score: 0.3, coverage: 1.0,
      lens_breakdown: { fundamental: { raw_score: 55, zscore: -0.1, weight_used: 0.2 }, technical: { raw_score: 60, zscore: 0.1, weight_used: 0.2 } },
      archetype: null, brief_created_at: '2026-12-11T08:00:00Z' },
  ],
});

describe('ML screener', () => {
  it('renders the plain-language banner, a sorted-by-rank table, and the universe coverage line', async () => {
    mockApi.mockResolvedValue(response());
    render(<MlScreener />);
    await screen.findByRole('table', { name: 'ML screener' });
    expect(screen.getAllByText(/does not predict returns and is not a buy signal/).length).toBeGreaterThan(0);
    expect(screen.getByText(/2 of 400 stocks/)).toBeTruthy();
    const rows = document.querySelectorAll('tr[data-row]');
    expect(rows[0].textContent).toContain('ALPHA');
    expect(rows[1].textContent).toContain('BETA');
  });

  it('switching the weighting tab triggers a refetch with the new weighting param', async () => {
    mockApi.mockImplementation((path: string) => Promise.resolve(response(path.includes('pc1') ? 'pc1' : 'equal')));
    render(<MlScreener />);
    await screen.findByRole('table', { name: 'ML screener' });
    expect(mockApi).toHaveBeenCalledWith(expect.stringContaining('weighting=equal'));
    fireEvent.click(screen.getByRole('tab', { name: 'PCA-derived' }));
    await screen.findByRole('table', { name: 'ML screener' });
    expect(mockApi).toHaveBeenCalledWith(expect.stringContaining('weighting=pc1'));
  });

  it('opens a side sheet showing the per-lens breakdown for the selected stock', async () => {
    mockApi.mockResolvedValue(response());
    render(<MlScreener />);
    await screen.findByRole('table', { name: 'ML screener' });
    fireEvent.click(document.querySelectorAll('tr[data-row]')[0]);
    const sheet = await screen.findByRole('dialog');
    expect(sheet.textContent).toContain('Fundamental');
    expect(sheet.textContent).toContain('Technical');
  });

  it('shows the real error with Retry instead of an empty table', async () => {
    mockApi.mockRejectedValueOnce(new Error('HTTP 502 from the backend')).mockResolvedValue(response());
    render(<MlScreener />);
    expect((await screen.findByRole('alert')).textContent).toContain('HTTP 502 from the backend');
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    await screen.findByRole('table', { name: 'ML screener' });
  });
});

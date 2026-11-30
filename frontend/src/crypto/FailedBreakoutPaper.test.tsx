import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { FailedBreakoutPaper } from './FailedBreakoutPaper';

const { apiRequest } = vi.hoisted(() => ({ apiRequest: vi.fn() }));
vi.mock('../api', () => ({ apiRequest, ApiRequestError: class extends Error {} }));
afterEach(() => { cleanup(); apiRequest.mockReset(); });

describe('FailedBreakoutPaper (TEST DATA)', () => {
  it('shows counts, too few trades below 100, and no live control', async () => {
    apiRequest.mockResolvedValue({ label: 'x', code_hash: 'abc', frozen_on: '2026-11-30', min_trades: 100, review_at: 2000, rule: 'Review.', latest: [], disclaimer: 'Hypothetical.',
      summary: { signals: 12, closed_trades: 4, open: 2, unfilled: 6, coins: 3, enough: false } });
    render(<FailedBreakoutPaper />);
    expect(await screen.findByText(/Too few trades: figures appear at 100; review at 2000/)).toBeTruthy();
    expect(screen.getByText(/Signals 12 · closed 4 · open 2/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: /live/i })).toBeNull();
  });
});

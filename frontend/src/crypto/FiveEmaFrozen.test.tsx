import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { FiveEmaFrozen } from './FiveEmaFrozen';

const { apiRequest } = vi.hoisted(() => ({ apiRequest: vi.fn() }));
vi.mock('../api', () => ({ apiRequest, ApiRequestError: class extends Error {} }));
afterEach(() => { cleanup(); apiRequest.mockReset(); });

const base = { label: '5 EMA short, frozen (Unproven)', code_hash: 'abc', frozen_on: '2026-11-30', symbol: 'BTCUSD', resolution: '5m', min_trades: 100, review_at: 300, rule: 'Review at 300.', latest: [], disclaimer: 'Hypothetical paper results.' };
const figures = { bps: 1.5, profit_factor: 1.1, win_pct: 17, without_best_5: 0.2 };

describe('FiveEmaFrozen (TEST DATA)', () => {
  it('says too few trades below 100 and offers no live control', async () => {
    apiRequest.mockResolvedValue({ ...base, variants: [{ variant: '5R', signals: 12, closed_trades: 9, open: 1, unfilled: 2, enough: false }] });
    render(<FiveEmaFrozen />);
    expect(await screen.findByText(/Too few trades: figures appear at 100; review at 300/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: /live/i })).toBeNull();
    expect(screen.getByText('Paper only')).toBeTruthy();
  });
  it('shows gross beside net once there are enough', async () => {
    apiRequest.mockResolvedValue({ ...base, variants: [{ variant: '6R', signals: 200, closed_trades: 150, open: 0, unfilled: 50, enough: true, gross: figures, net_1bp: { ...figures, bps: -11.3 }, net_2bp: { ...figures, bps: -12.3 } }] });
    render(<FiveEmaFrozen />);
    expect(await screen.findByText('-11.30')).toBeTruthy();
    expect(screen.getByText('-12.30')).toBeTruthy();
    expect(screen.queryByText(/Too few trades/)).toBeNull();
  });
});

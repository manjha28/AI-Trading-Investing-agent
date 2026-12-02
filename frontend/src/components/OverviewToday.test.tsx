import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { GettingStarted, TodayPanel } from './OverviewToday';

const mockApi = vi.hoisted(() => vi.fn());
vi.mock('../api', () => ({ apiRequest: mockApi }));
afterEach(() => { cleanup(); mockApi.mockReset(); window.localStorage.clear(); });

// TEST DATA ONLY: hand-made report payloads.
const row = (symbol: string, o = {}) => ({ instrument_id: `id-${symbol}`, symbol, name: `${symbol} Ltd`, held: false, action: 'x', price: { change_pct: '1.256', stale: false }, ...o });
const report = (bucket: string, rows: unknown[]) => ({ as_of: '2026-12-02T12:00:00+00:00', counts: { buy: 4, setup_waiting: 0, radar: 1, hold: 0, no_new_entry: 2, stale_data: 1, not_enough_data: 0 }, buckets: { [bucket]: rows }, disclaimer: 'x' });

describe('TodayPanel', () => {
  it('groups today\'s research, shows counts and unknowns honestly, and opens a stock\'s research', async () => {
    mockApi.mockImplementation((path: string) => {
      if (path.includes('bucket=buy')) return Promise.resolve(report('buy', [row('AAA'), row('BBB', { price: { change_pct: null, stale: true } })]));
      if (path.includes('bucket=radar')) return Promise.resolve(report('radar', [row('CCC')]));
      if (path.includes('forward-record')) return Promise.resolve({ available: false, message: 'none' });
      return Promise.resolve(report('x', []));
    });
    const open = vi.fn(); const all = vi.fn();
    render(<TodayPanel onOpenResearch={open} onSeeAll={all} />);
    const ready = await screen.findByRole('article', { name: 'Ready or waiting for an entry' });
    expect(within(ready).getByText('AAA')).toBeTruthy();
    expect(within(ready).getByText('+1.26%')).toBeTruthy();
    expect(within(ready).getByText('— · old')).toBeTruthy();                                   // unknown price change is a dash, and says it is old
    expect(within(ready).getByText('+2 more')).toBeTruthy();                                   // 4 in the bucket, 2 shown
    expect(within(screen.getByRole('article', { name: 'Holding' })).getByText('No held stock has research yet.')).toBeTruthy();
    expect(screen.getByText(/3 stocks on your lists are not actionable today/)).toBeTruthy();   // no_new_entry 2 + stale 1
    expect(screen.getByText('Decision support, not investment advice.')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'AAA, open research' }));
    expect(open).toHaveBeenCalledWith('id-AAA');
    fireEvent.click(screen.getByRole('button', { name: 'Open full research' }));
    expect(all).toHaveBeenCalled();
  });

  it('says what went wrong and lets the user retry', async () => {
    mockApi.mockImplementation((path: string) => (path.includes('daily-report') ? Promise.reject(new Error('Verify your email address first.')) : Promise.resolve({ available: false, message: 'none' })));
    render(<TodayPanel onOpenResearch={() => undefined} onSeeAll={() => undefined} />);
    await waitFor(() => expect(screen.getByRole('alert').textContent).toMatch(/Verify your email address first/));
    expect(screen.getByRole('button', { name: 'Retry' })).toBeTruthy();
  });
});

describe('GettingStarted', () => {
  const facts = { twoFactorEnabled: true, brokerConnected: false, hasPortfolio: false, hasWatchlist: false };
  it('shows progress, opens the right page for each open step, and can be hidden for good', () => {
    const go = vi.fn();
    const { unmount } = render(<GettingStarted facts={facts} go={go} />);
    expect(screen.getByText('1 of 4 done')).toBeTruthy();
    expect(screen.getAllByRole('button', { name: 'Open' }).length).toBe(3);                      // the finished step has no button
    fireEvent.click(screen.getAllByRole('button', { name: 'Open' })[0]);
    expect(go).toHaveBeenCalledWith('brokers');
    fireEvent.click(screen.getByRole('button', { name: 'Hide' }));
    expect(screen.queryByLabelText('Getting started')).toBeNull();
    unmount();
    render(<GettingStarted facts={facts} go={go} />);
    expect(screen.queryByLabelText('Getting started')).toBeNull();                               // stays hidden next visit
  });
  it('disappears by itself once every step is done', () => {
    render(<GettingStarted facts={{ twoFactorEnabled: true, brokerConnected: true, hasPortfolio: true, hasWatchlist: true }} go={() => undefined} />);
    expect(screen.queryByLabelText('Getting started')).toBeNull();
  });
});

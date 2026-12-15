import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { CallChips, OurCalls, timingText, type Call, type Timing } from './DailyReport';

// Test data only: hand-written calls, never real prices.
const timing: Timing = { target: { chance_pct: 54, sessions: 9, by: '2026-12-28', range: [5, 14] }, stop: { chance_pct: 31, sessions: 4, by: '2026-12-19', range: [2, 7] }, neither_pct: 15, window_sessions: 15, sample: 480, from: '2026-12-15', basis: 'From this stock.' };
const base = { instrument_id: 'i1', name: 'Alpha Ltd', venue: 'NSE', horizon: 'swing', verdict: 'buy_on_trigger', called_on: '2026-12-10', entry: 100, stop: 95, target: 110, timing } as const;
const calls: Call[] = [
  { ...base, symbol: 'AAA', status: 'open', status_text: 'In trade', result: 'open', return_pct: 3.2, notes: [{ on: '2026-12-12', kind: 'review', text: 'Our latest check rates it Watch. The call stands with its stop.' }] },
  { ...base, instrument_id: 'i2', symbol: 'BBB', status: 'target_hit', status_text: 'Target hit', result: 'right', return_pct: 10 },
  { ...base, instrument_id: 'i3', symbol: 'CCC', status: 'stop_hit', status_text: 'Stop hit', result: 'wrong', return_pct: -5 },
  { ...base, instrument_id: 'i4', symbol: 'DDD', status: 'book_profit', status_text: 'Book profit', result: 'open', return_pct: 6, stop_now: 100, target2: 120, part_book: true },
];
afterEach(() => cleanup());

describe('Our calls', () => {
  it('says when the target and the stop are expected', () => {
    expect(timingText(timing)).toContain('Target in about 9 sessions');
    expect(timingText(timing)).toContain('stop in about 4 sessions');
    expect(timingText(null)).toBeNull();
  });

  it('lists open calls first, filters to the closed ones and shows the hit rate', () => {
    const onOpen = vi.fn();
    const record = { calls: 4, open: 2, closed: 2, right: 1, hit_rate_pct: 50, avg_return_pct: 2.5, no_trade: 0 };
    render(<OurCalls tracked={{ calls, summary: { calls: 4, resolved: 2, right: 1, hit_rate_pct: 50, rule: 'Rule.', by_horizon: { swing: record } } }} onOpen={onOpen} />);
    expect(screen.getByText('1 of 2 closed calls went right (50%)')).toBeTruthy();
    expect(screen.getByText('1 of 2 right (50%)')).toBeTruthy();
    expect(screen.getByText('AAA')).toBeTruthy();
    expect(screen.getByText('DDD')).toBeTruthy();
    expect(screen.getByText(/The call stands with its stop/)).toBeTruthy();
    expect(screen.queryByText('BBB')).toBeNull();
    fireEvent.change(screen.getByLabelText('Show calls'), { target: { value: 'right' } });
    expect(screen.getByText('BBB')).toBeTruthy();
    expect(screen.queryByText('CCC')).toBeNull();
  });

  it('marks a stock with its open call', () => {
    render(<CallChips calls={[calls[0]]} />);
    expect(screen.getByText(/In trade \+3.2%/)).toBeTruthy();
  });
});

import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { BacktestResults, PAGE_SIZE, ResultsView, RunList, verdictOf } from './BacktestResults';
import type { SingleResult, Trade } from './types';

// TEST DATA only.
const trade = (i: number): Trade => ({ instrument_id: 'x', symbol: `SYM${i}`, side: 'long', qty: '1', signal_time: '', entry_time: new Date(Date.UTC(2026, 10, 1, 4, i)).toISOString(), exit_time: new Date(Date.UTC(2026, 10, 1, 5, i)).toISOString(),
  entry_raw: '1', entry_fill: '1', exit_raw: '1', exit_fill: '1', exit_reason: 'target', stop_initial: '0.5', target: '2', gross_pnl: '1', slippage_cost: '0', charges: '0', net_pnl: '1', r_multiple: '1', holding_minutes: 1, ambiguous_stop_and_target_same_bar: false, explain: null });
const result = (net: string, reliable = true, trades = 60): SingleResult => ({
  metrics: { net_profit: net, return_pct: 1, total_trades: trades, winning_trades: 1, win_rate: 0.5, avg_win: '2', avg_loss: '-1', max_drawdown_amount: '-1', max_drawdown_pct: -1, gross_pnl_before_costs: net, total_charges: '0', total_slippage: '0' },
  sample: { trades, reliable }, equity_curve: [{ t: '2026-11-01T04:00:00Z', equity: 100, drawdown_pct: 0 }, { t: '2026-11-02T04:00:00Z', equity: 101, drawdown_pct: 0 }],
  monthly: [{ month: '2026-11', net_pnl: net, return_pct_of_initial: 1 }], trades: Array.from({ length: trades }, (_, i) => trade(i)),
} as unknown as SingleResult);

describe('backtest results', () => {
  it('says Yes only when there is money left after charges, No otherwise', () => {
    expect(verdictOf(result('10'), null)).toMatchObject({ tone: 'yes', word: 'Yes' });
    expect(verdictOf(result('-10'), null)).toMatchObject({ tone: 'no', word: 'No' });
    expect(verdictOf(result('0'), null).word).toBe('No');
    expect(verdictOf(result('-10'), null).sentence).toBe('It lost ₹10.00 over 60 trades.');
  });
  it('refuses to trust a sample under the minimum, even a profitable one', () => {
    expect(verdictOf(result('10', false, 3), null)).toMatchObject({ tone: 'few', word: 'Too few trades to trust' });
  });
  it('shows a clear empty state when nothing is stored', () => {
    render(<BacktestResults history={[]} onCsv={vi.fn()} exporting={false} />);
    expect(screen.getByText('No backtest has been stored for this strategy')).toBeTruthy();
  });
  it('lists trades newest first, one page at a time', () => {
    render(<ResultsView r={result('10', true, 60)} asOf="2026-11-30T02:00:00Z" window={null} split={null} variants={null} runs={1} />);
    expect(PAGE_SIZE).toBe(25);
    expect(screen.getByText('1–25 of 60')).toBeTruthy();
    expect(screen.getByText('SYM59')).toBeTruthy();
    expect(screen.queryByText('SYM34')).toBeNull();
    fireEvent.click(screen.getByText('Next ›'));
    expect(screen.getByText('26–50 of 60')).toBeTruthy();
    expect(screen.getByText('SYM34')).toBeTruthy();
    fireEvent.click(screen.getByText('Next ›'));
    expect(screen.getByText('51–60 of 60')).toBeTruthy();
    expect((screen.getByText('Next ›') as HTMLButtonElement).disabled).toBe(true);
  });
  it('lists previous backtests, opens one, and deletes only after a second click', () => {
    const onOpen = vi.fn();
    const onDelete = vi.fn();
    const row = { id: 'r9', status: 'completed', kind: 'single', strategy_name: 'Trend', symbols: ['AAA', 'BBB', 'CCC'], created_at: '2026-11-30T02:46:00Z', config: { start: '2026-10-31T00:00:00Z', end: '2026-11-30T23:59:59Z' }, metrics: { total_trades: 132, win_rate: 0.2652, net_profit: '-372.85' } };
    render(<RunList history={[row as never]} onOpen={onOpen} onDelete={onDelete} opening={null} />);
    expect(screen.getByText('-₹372.85')).toBeTruthy();
    expect(screen.getByText('AAA, BBB +1')).toBeTruthy();
    fireEvent.click(screen.getByText('Open'));
    expect(onOpen).toHaveBeenCalledWith('r9');
    fireEvent.click(screen.getByText('Delete'));
    expect(onDelete).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText('Delete for good'));
    expect(onDelete).toHaveBeenCalledWith('r9');
  });
});

import { useEffect, useMemo, useState } from 'react';
import { apiRequest } from '../api';
import { LineChart } from './charts';
import { fmtTime, lab, messageOf } from './lab';
import { Empty, Notice } from './shared';
import type { RunRow, SingleResult, Trade } from './types';

/** "Did this strategy make money?" in plain words, read from the stored backtest run. Nothing is re-run or re-priced here. */
export const PAGE_SIZE = 25;
const IST = 'Asia/Kolkata';

const rupees = (v: number | string | null | undefined, sign = false) => {
  if (v === null || v === undefined || v === '' || !Number.isFinite(Number(v))) return '—';
  const n = Number(v);
  return `${n < 0 ? '-' : sign && n > 0 ? '+' : ''}₹${Math.abs(n).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
};
const day = (iso: string) => new Date(iso).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric', timeZone: IST });
const WHY: Record<string, string> = { target: 'Target', target_gap: 'Target (gap)', stop_loss: 'Stop', stop_gap: 'Stop (gap)', square_off: 'End of day', session_end: 'End of day', signal_exit: 'Exit signal', max_hold: 'Time limit' };
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

export type Verdict = { tone: 'yes' | 'no' | 'few'; word: string; sentence: string };

export function verdictOf(r: SingleResult, window: { start: string; end: string } | null): Verdict {
  const net = Number(r.metrics.net_profit);
  const n = r.sample.trades;
  const period = window ? `, ${day(window.start)} to ${day(window.end)}` : '';
  const outcome = `It ${net > 0 ? 'made' : 'lost'} ${rupees(Math.abs(net))} over ${n} trade${n === 1 ? '' : 's'}${period}.`;
  if (!r.sample.reliable) return { tone: 'few', word: 'Too few trades to trust', sentence: outcome };
  return { tone: net > 0 ? 'yes' : 'no', word: net > 0 ? 'Yes' : 'No', sentence: outcome };
}

type Bar = { timestamp: string; open: string; high: string; low: string; close: string };

function TradeCandles({ trade }: { trade: Trade }) {
  const [bars, setBars] = useState<Bar[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    setBars(null);
    setError(null);
    const start = new Date(Date.parse(trade.entry_time) - 20 * 60_000).toISOString();
    const end = new Date(Date.parse(trade.exit_time) + 15 * 60_000).toISOString();
    const q = new URLSearchParams({ interval: '1m', start, end, limit: '500' });
    apiRequest<{ bars: Bar[] }>(`/market-data/instruments/${trade.instrument_id}/history?${q}`)
      .then((h) => { if (live) setBars(h?.bars ?? []); })
      .catch((e: unknown) => { if (live) setError(messageOf(e)); });
    return () => { live = false; };
  }, [trade]);
  const levels = ([['Entry', trade.entry_fill, 'entry'], ['Exit', trade.exit_fill, 'exit'], ['Stop', trade.stop_initial, 'stop']] as const).filter(([, v]) => v !== null && v !== '');
  const W = 1000;
  const H = 220;
  const values = [...(bars ?? []).flatMap((b) => [Number(b.high), Number(b.low)]), ...levels.map(([, v]) => Number(v))];
  const hi = Math.max(...values);
  const lo = Math.min(...values);
  const y = (v: number) => 12 + ((hi - v) / (hi - lo || 1)) * (H - 24);
  const step = W / Math.max(bars?.length ?? 1, 1);
  return (
    <section className="sl-card" aria-label="Selected trade">
      <h4>Selected trade: {trade.side} {trade.symbol}, {fmtTime(trade.entry_time)} to {fmtTime(trade.exit_time)}</h4>
      {error && <Notice tone="bad">Candles could not be loaded: {error}</Notice>}
      {!error && bars === null && <p className="sl-muted" role="status">Loading candles…</p>}
      {bars?.length === 0 && <p className="sl-muted">No stored candles for this trade.</p>}
      {bars && bars.length > 0 && (
        <svg className="bt-svg" viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" height={H} role="img" aria-label="Candles with entry, exit and stop">
          {bars.map((b, i) => {
            const up = Number(b.close) >= Number(b.open);
            return (
              <g key={b.timestamp} className={up ? 'bt-up' : 'bt-down'}>
                <line x1={i * step + step / 2} x2={i * step + step / 2} y1={y(Number(b.high))} y2={y(Number(b.low))} />
                <rect x={i * step + step * 0.2} width={step * 0.6} y={y(Math.max(Number(b.open), Number(b.close)))} height={Math.max(Math.abs(y(Number(b.open)) - y(Number(b.close))), 1)} />
              </g>
            );
          })}
          {levels.map(([name, v, cls]) => <line key={name} className={`bt-level bt-${cls}`} x1={0} x2={W} y1={y(Number(v))} y2={y(Number(v))} />)}
        </svg>
      )}
      <p className="bt-legend">{levels.map(([name, v, cls]) => <span key={name} className={`bt-${cls}`}>{name} {v}</span>)}</p>
    </section>
  );
}

function Trades({ trades }: { trades: Trade[] }) {
  const newest = useMemo(() => [...trades].sort((a, b) => b.entry_time.localeCompare(a.entry_time)), [trades]);
  const [page, setPage] = useState(0);
  const [picked, setPicked] = useState<Trade | null>(null);
  useEffect(() => { setPage(0); setPicked(null); }, [trades]);
  const pages = Math.max(1, Math.ceil(newest.length / PAGE_SIZE));
  const rows = newest.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE);
  return (
    <>
      <section className="sl-card">
        <h4>Trades, newest first</h4>
        {!newest.length ? <p className="sl-muted">This run made no trades.</p> : (
          <>
            <table className="sl-table sl-compact bt-trades" aria-label="Trade list">
              <thead><tr><th>Date and time</th><th>Stock</th><th>Side</th><th className="sl-r">Entry</th><th className="sl-r">Exit</th><th>Why it closed</th><th className="sl-r">Result</th><th className="sl-r">In R</th></tr></thead>
              <tbody>{rows.map((t) => (
                <tr key={`${t.instrument_id}-${t.entry_time}-${t.side}`} className={`sl-click${picked === t ? ' bt-picked' : ''}`} onClick={() => setPicked(t)}>
                  <td><button type="button" className="sl-link" onClick={() => setPicked(t)}>{fmtTime(t.entry_time)}</button></td><td>{t.symbol}</td><td>{t.side}</td><td className="sl-r">{t.entry_fill}</td><td className="sl-r">{t.exit_fill}</td>
                  <td>{WHY[t.exit_reason] ?? t.exit_reason.replace(/_/g, ' ')}</td><td className={`sl-r ${Number(t.net_pnl) > 0 ? 'sl-pos' : 'sl-neg'}`}>{rupees(t.net_pnl, true)}</td><td className="sl-r">{t.r_multiple ?? '—'}</td>
                </tr>
              ))}</tbody>
            </table>
            <div className="bt-pager">
              <span className="sl-muted">{page * PAGE_SIZE + 1}–{page * PAGE_SIZE + rows.length} of {newest.length}</span>
              <button type="button" disabled={page === 0} onClick={() => setPage(page - 1)}>‹ Previous</button>
              <button type="button" disabled={page >= pages - 1} onClick={() => setPage(page + 1)}>Next ›</button>
              <span className="sl-muted">Click a trade to see it on a chart.</span>
            </div>
          </>
        )}
      </section>
      {picked && <TradeCandles trade={picked} />}
    </>
  );
}

type Split = { split_at?: string; out_of_sample?: { net_profit?: string; total_trades?: number } | null };

export function ResultsView({ r, asOf, window, split, variants, runs }: {
  r: SingleResult; asOf: string; window: { start: string; end: string } | null; split: Split | null; variants: number | null; runs: number;
}) {
  const m = r.metrics;
  const num = (k: string) => Number(m[k] ?? 0);
  const net = num('net_profit');
  const v = verdictOf(r, window);
  const gst = Number((m.cost_components as unknown as Record<string, string> | undefined)?.gst ?? 0);
  const money: [string, number | null, string?][] = [
    ['Result before charges', num('gross_pnl_before_costs')],
    ['Broker and exchange fees', -(num('total_charges') - gst)],
    ['GST', -gst],
    ['Funding', null, 'not charged on shares'],
    ['Slippage', num('total_slippage') ? -num('total_slippage') : null, 'set to 0 in this run'],
    ['Net after charges', net],
  ];
  const biggest = Math.max(...money.map(([, x]) => Math.abs(x ?? 0)), 1e-9);
  const years = [...new Set(r.monthly.map((x) => x.month.slice(0, 4)))].sort();
  const splitInside = !!split?.split_at && r.equity_curve.length > 1 && split.split_at > r.equity_curve[0].t && split.split_at < r.equity_curve[r.equity_curve.length - 1].t;
  const tradingDays = new Set(r.trades.map((t) => t.entry_time.slice(0, 10))).size;
  const winRate = m.win_rate === null || m.win_rate === undefined ? '—' : `${(num('win_rate') * 100).toFixed(1)}%`;
  const kpis: [string, string, string, string, string?][] = [
    ['Net result after charges', rupees(net, true), `${num('return_pct').toFixed(2)}% of the starting balance`, 'What you would have gained or lost after every charge', net > 0 ? 'sl-pos' : 'sl-neg'],
    ['Win rate', winRate, `${m.winning_trades ?? '—'} of ${m.total_trades ?? '—'} trades made money`, 'The share of trades that ended in profit'],
    ['Average win vs loss', `${rupees(m.avg_win as string)} vs ${rupees(Math.abs(num('avg_loss')))}`, num('avg_win') >= Math.abs(num('avg_loss')) ? 'a typical winner is bigger than a typical loser' : 'a typical winner is smaller than a typical loser', 'The typical size of a winning trade against a losing one'],
    ['Worst drawdown', rupees(m.max_drawdown_amount as string), `${num('max_drawdown_pct').toFixed(2)}%: the biggest drop from a high point`, 'The largest fall in balance from a peak', 'sl-neg'],
  ];
  return (
    <div className="bt-results" aria-label="Backtest results">
      <p className="sl-muted">As of {fmtTime(asOf)} · hypothetical results from stored 1-minute candles, never your portfolio · decision support, not investment advice</p>
      <div className={`bt-verdict bt-${v.tone}`} role="status">Did it make money after all charges? <strong>{v.word}.</strong> {v.sentence}</div>
      <div className="bt-kpis">
        {kpis.map(([label, value, note, hint, cls]) => <div key={label} className="sl-card bt-kpi" title={hint}><span>{label} <abbr title={hint}>?</abbr></span><strong className={cls ?? ''}>{value}</strong><small>{note}</small></div>)}
      </div>
      <section className="sl-card">
        <h4>Balance over time</h4>
        <LineChart points={r.equity_curve.map((p) => ({ t: p.t, v: p.equity }))} label="Balance" />
        <h4>Drawdown (distance below the highest balance so far)</h4>
        <LineChart points={r.equity_curve.map((p) => ({ t: p.t, v: p.drawdown_pct }))} label="Drawdown %" color="var(--negative)" fill maxY={0} format={(x) => `${x.toFixed(1)}%`} />
        <p className="sl-muted">{splitInside ? `Holdout starts ${day(split!.split_at!)}: trades after that date were not used to shape the strategy. That part is the one to trust.` : 'This run has no untouched "holdout" period inside it.'}</p>
      </section>
      <div className="bt-two">
        <section className="sl-card" aria-label="Where the money went">
          <h4>Where the money went</h4>
          {money.map(([name, x, none]) => (
            <div key={name} className="bt-money"><span>{name}</span><div className="bt-track">{x !== null && <i className={x > 0 ? 'bt-gain' : 'bt-loss'} style={{ width: `${(Math.abs(x) / biggest) * 100}%` }} />}</div><b>{x === null ? none : rupees(x, true)}</b></div>
          ))}
        </section>
        <section className="sl-card" aria-label="Can I trust this?">
          <h4>Can I trust this?</h4>
          <ul className="bt-trust">
            <li><b>Versions tried:</b> {variants === null ? `not recorded (${runs} stored run${runs === 1 ? '' : 's'} of this strategy)` : `${variants} in the latest sensitivity test`}.</li>
            <li><b>Holdout result:</b> {split?.out_of_sample ? `${rupees(split.out_of_sample.net_profit, true)} over ${split.out_of_sample.total_trades ?? '—'} trades` : 'none stored. Run "In-sample vs out-of-sample" to test it on data it has not seen'}.</li>
            <li><b>At twice the slippage:</b> {num('total_slippage') > 0 ? `${net - num('total_slippage') > 0 ? 'still makes money' : 'does not make money'} (about ${rupees(net - num('total_slippage'), true)}, same trades)` : 'not tested: this run assumed no slippage, so real results would likely be worse'}.</li>
            <li>{tradingDays} trading day{tradingDays === 1 ? '' : 's'} had trades.</li>
            <li>A backtest is not a promise.</li>
          </ul>
        </section>
      </div>
      <section className="sl-card">
        <h4>Month by month</h4>
        <table className="sl-table sl-compact bt-months" aria-label="Monthly profit">
          <thead><tr><th>Year</th>{MONTHS.map((x) => <th key={x}>{x}</th>)}</tr></thead>
          <tbody>{years.map((y) => (
            <tr key={y}><td>{y}</td>{MONTHS.map((x, i) => {
              const row = r.monthly.find((q) => q.month === `${y}-${String(i + 1).padStart(2, '0')}`);
              return <td key={x} className={row ? (Number(row.net_pnl) > 0 ? 'bt-cell-up' : 'bt-cell-down') : ''}>{row ? Math.round(Number(row.net_pnl)).toLocaleString('en-IN') : ''}</td>;
            })}</tr>
          ))}</tbody>
        </table>
        <p className="sl-muted">Net profit in rupees for each month; empty means no data.</p>
      </section>
      <Trades trades={r.trades} />
    </div>
  );
}

/** Loads the newest stored single run of the chosen strategy (plus any stored holdout and sensitivity runs) and shows it. */
export function BacktestResults({ history, onCsv, exporting }: { history: RunRow[]; onCsv: () => void; exporting: boolean }) {
  const done = history.filter((h) => h.status === 'completed');
  const single = done.find((h) => h.kind === 'single');
  const splitId = done.find((h) => h.kind === 'is_oos')?.id;
  const sweepId = done.find((h) => h.kind === 'sensitivity')?.id;
  const [run, setRun] = useState<RunRow | null>(null);
  const [split, setSplit] = useState<Split | null>(null);
  const [variants, setVariants] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let live = true;
    setRun(null); setSplit(null); setVariants(null); setError(null);
    if (!single) return undefined;
    lab<RunRow>(`/backtests/${single.id}`).then((r) => { if (live) setRun(r); }).catch((e) => { if (live) setError(messageOf(e)); });
    if (splitId) lab<RunRow>(`/backtests/${splitId}`).then((r) => { if (live) setSplit((r.result ?? null) as Split | null); }).catch(() => undefined);
    if (sweepId) lab<RunRow>(`/backtests/${sweepId}`).then((r) => { const grid = (r.result as { grid?: unknown[] } | undefined)?.grid; if (live) setVariants(grid ? grid.length : null); }).catch(() => undefined);
    return () => { live = false; };
  }, [single?.id, splitId, sweepId, attempt]);

  if (!single) return <Empty title="No backtest has been stored for this strategy">Choose instruments and dates, then press "Run backtest". The results will appear here.</Empty>;
  if (error) return <Notice tone="bad">The stored result could not be loaded: {error} <button type="button" className="sl-link" onClick={() => setAttempt(attempt + 1)}>Retry</button></Notice>;
  if (!run) return <p className="sl-muted" role="status" aria-busy="true">Loading the stored result…</p>;
  const result = run.result as Partial<SingleResult> | undefined;
  if (!result?.metrics || !result.sample || !result.trades || !result.equity_curve) return <Empty title="This run has no plain-language summary">Its figures are under the other tabs.</Empty>;
  const config = run.config as { start?: string; end?: string };
  const last = result.equity_curve[result.equity_curve.length - 1]?.t;
  const window = config.start && last ? { start: config.start, end: last } : null;
  return (
    <>
      <ResultsView r={result as SingleResult} asOf={run.finished_at ?? run.created_at} window={window} split={split} variants={variants} runs={done.length} />
      <p><button type="button" className="sl-link bt-csv" disabled={exporting} onClick={onCsv}>{exporting ? 'Preparing CSV…' : 'Download completed reports (CSV)'}</button></p>
    </>
  );
}

const KIND: Record<string, string> = { single: 'Single run', is_oos: 'In-sample vs out-of-sample', walk_forward: 'Walk-forward', sensitivity: 'Parameter sensitivity' };

/** Previous backtests, newest first, as in the crypto Strategy Lab: open one for its full results, or delete it. */
export function RunList({ history, onOpen, onDelete, opening, selected }: {
  history: RunRow[]; onOpen: (id: string) => void; onDelete: (id: string) => void; opening: string | null; selected?: string;
}) {
  const [confirm, setConfirm] = useState<string | null>(null);
  return (
    <section className="sl-card" aria-label="Previous backtests">
      <h4>Previous backtests <span className="sl-muted">({history.length})</span></h4>
      {!history.length ? <Empty title="No backtests yet">Choose a strategy, stocks and dates above, then press "Run backtest".</Empty> : (
        <div className="sl-scroll" role="region" aria-label="Backtest history" tabIndex={0}>
          <table className="sl-table sl-compact bt-runs">
            <thead><tr><th>Run on</th><th>Strategy</th><th>Stocks</th><th>Period tested</th><th className="sl-r">Trades</th><th className="sl-r">Win rate</th><th className="sl-r">Net result</th><th>Status</th><th /><th /></tr></thead>
            <tbody>{history.map((h) => {
              const c = h.config as { start?: string; end?: string };
              const m = h.metrics ?? {};
              const net = m.net_profit === undefined || m.net_profit === null ? null : Number(m.net_profit);
              const symbols = h.symbols ?? [];
              const name = h.strategy_name ?? '—';
              return (
                <tr key={h.id} className={selected === h.id ? 'bt-picked' : ''}>
                  <td>{fmtTime(h.created_at)}</td>
                  <td>{name}{h.kind !== 'single' && <small className="sl-muted"> · {KIND[h.kind] ?? h.kind}</small>}</td>
                  <td title={symbols.join(', ')}>{symbols.length ? `${symbols.slice(0, 2).join(', ')}${symbols.length > 2 ? ` +${symbols.length - 2}` : ''}` : '—'}</td>
                  <td>{c.start && c.end ? `${day(c.start)} to ${day(c.end.slice(0, 10))}` : '—'}</td>
                  <td className="sl-r">{m.total_trades ?? '—'}</td>
                  <td className="sl-r">{m.win_rate === undefined || m.win_rate === null ? '—' : `${(Number(m.win_rate) * 100).toFixed(1)}%`}</td>
                  <td className={`sl-r ${net === null ? '' : net > 0 ? 'sl-pos' : 'sl-neg'}`}>{rupees(net, true)}</td>
                  <td title={h.error ?? ''}>{h.status === 'completed' ? 'hypothetical' : h.status}</td>
                  <td>{h.status === 'completed' && <button type="button" className="sl-link" disabled={opening !== null} onClick={() => onOpen(h.id)}>{opening === h.id ? 'Opening…' : 'Open'}</button>}</td>
                  <td>{h.status === 'queued' || h.status === 'running' ? null : confirm === h.id
                    ? <span role="group" aria-label="Confirm delete"><button type="button" className="sl-link sl-neg" onClick={() => { setConfirm(null); onDelete(h.id); }}>Delete for good</button> <button type="button" className="sl-link" onClick={() => setConfirm(null)}>Keep</button></span>
                    : <button type="button" className="sl-link" aria-label={`Delete ${name} run`} onClick={() => setConfirm(h.id)}>Delete</button>}</td>
                </tr>
              );
            })}</tbody>
          </table>
        </div>
      )}
    </section>
  );
}

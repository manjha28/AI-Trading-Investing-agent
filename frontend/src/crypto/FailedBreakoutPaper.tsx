import { useEffect, useState } from 'react';
import { apiRequest } from '../api';
import { messageOf } from './cryptoApi';

type Figures = { bps: number; profit_factor: number | null; win_pct: number; without_best_5: number | null };
type Summary = { signals: number; closed_trades: number; open: number; unfilled: number; coins: number; enough: boolean; gross?: Figures; net?: Figures };
type Signal = { symbol: string; signal_time: string; status: string; fill: string | null; stop: string; target: string | null; exit_reason: string | null; gross_bps: string | null; net_bps: string | null };
type View = { label: string; code_hash: string; frozen_on: string; min_trades: number; review_at: number; rule: string; summary: Summary; latest: Signal[]; disclaimer: string };

const num = (v: number | string | null | undefined, d = 2) => (v === null || v === undefined ? '—' : Number(v).toFixed(d));
const when = (v: string) => new Date(v.endsWith('Z') || v.includes('+') ? v : `${v}Z`).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata', day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' });

/** The frozen failed-breakout short, tracked on paper across Delta perpetuals. No live switch; it can send nothing. */
export function FailedBreakoutPaper() {
  const [view, setView] = useState<View | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    apiRequest<View>('/crypto-delta/failed-breakout-paper').then((v) => setView(v && v.summary ? v : null)).catch((e) => setError(messageOf(e)));
  }, []);
  if (error) return <p role="alert" className="crypto-error">Failed-breakout test: {error}</p>;
  if (!view) return null;
  const s = view.summary;
  return (
    <section className="crypto-frozen" aria-label="Failed breakout paper test">
      <h3>Failed-breakout short <span className="chip">Paper only</span></h3>
      <p className="crypto-sub">{view.label} · 15m, all Delta perpetuals that pass the liquidity test · frozen {view.frozen_on} · code {view.code_hash}. {view.rule}</p>
      <p>Signals {s.signals} · closed {s.closed_trades} · open {s.open} · unfilled {s.unfilled} · coins {s.coins}</p>
      {s.enough ? (
        <table className="crypto-table"><thead><tr><th>Figures</th><th>bps per trade</th><th>Profit factor</th><th>Win %</th><th>bps without best 5</th></tr></thead>
          <tbody>{([['Before costs', s.gross], ['After modelled costs', s.net]] as [string, Figures | undefined][]).map(([name, f]) => (
            <tr key={name}><td>{name}</td><td>{num(f?.bps)}</td><td>{num(f?.profit_factor)}</td><td>{num(f?.win_pct, 1)}</td><td>{num(f?.without_best_5)}</td></tr>))}</tbody></table>
      ) : <p className="crypto-sub">Too few trades: figures appear at {view.min_trades}; review at {view.review_at}.</p>}
      {view.latest.length > 0 && (
        <details><summary>Latest trades</summary>
          <table className="crypto-table"><thead><tr><th>Signal (IST)</th><th>Coin</th><th>Status</th><th>Fill</th><th>Stop</th><th>Target</th><th>Exit</th><th>Gross bps</th><th>Net bps</th></tr></thead>
            <tbody>{view.latest.map((x) => <tr key={`${x.symbol}-${x.signal_time}`}><td>{when(x.signal_time)}</td><td>{x.symbol}</td><td>{x.status}</td><td>{x.fill ?? '—'}</td><td>{x.stop}</td><td>{x.target ?? '—'}</td><td>{x.exit_reason ?? '—'}</td><td>{num(x.gross_bps)}</td><td>{num(x.net_bps)}</td></tr>)}</tbody></table>
        </details>
      )}
      <p className="crypto-sub">{view.disclaimer}</p>
    </section>
  );
}

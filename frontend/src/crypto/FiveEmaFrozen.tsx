import { useEffect, useState } from 'react';
import { apiRequest } from '../api';
import { messageOf } from './cryptoApi';

type Figures = { bps: number; profit_factor: number | null; win_pct: number; without_best_5: number | null };
type Variant = { variant: string; signals: number; closed_trades: number; open: number; unfilled: number; enough: boolean; gross?: Figures; net_1bp?: Figures; net_2bp?: Figures; net_1bp_without_best_10?: number | null };
type Signal = { variant: string; signal_time: string; status: string; entry_level: string; fill: string | null; stop: string; target: string | null; exit_reason: string | null; gross_bps: string | null; net_bps_1: string | null; r: string | null };
type View = { label: string; code_hash: string; frozen_on: string; symbol: string; resolution: string; min_trades: number; review_at: number; rule: string; variants: Variant[]; latest: Signal[]; disclaimer: string };

const num = (v: number | string | null | undefined, d = 2) => (v === null || v === undefined ? '—' : Number(v).toFixed(d));
const when = (v: string) => new Date(v.endsWith('Z') || v.includes('+') ? v : `${v}Z`).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata', day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' });

/** The frozen 5 EMA short, tracked on paper. It has no live switch and can send nothing. */
export function FiveEmaFrozen() {
  const [view, setView] = useState<View | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    apiRequest<View>('/crypto-delta/five-ema-frozen').then((v) => setView(v && Array.isArray(v.variants) ? v : null)).catch((e) => setError(messageOf(e)));
  }, []);
  if (error) return <p role="alert" className="crypto-error">5 EMA frozen test: {error}</p>;
  if (!view) return null;
  const rows: [string, (f: Figures) => string][] = [['bps per trade', (f) => num(f.bps)], ['profit factor', (f) => num(f.profit_factor)], ['win %', (f) => num(f.win_pct, 1)], ['bps without best 5', (f) => num(f.without_best_5)]];
  return (
    <section className="crypto-frozen" aria-label="5 EMA frozen paper test">
      <h3>5 EMA frozen <span className="chip">Paper only</span></h3>
      <p className="crypto-sub">{view.label} · {view.symbol} {view.resolution} · frozen {view.frozen_on} · code {view.code_hash}. {view.rule}</p>
      <table className="crypto-table">
        <thead><tr><th>Target</th><th>Closed trades</th><th>Open</th><th>Unfilled signals</th><th>Measure</th><th>Before costs</th><th>Fees + 1 bp slippage</th><th>Fees + 2 bp slippage</th></tr></thead>
        <tbody>{view.variants.map((v) => (v.enough ? rows.map(([name, get], i) => (
          <tr key={`${v.variant}-${name}`}>{i === 0 && <><td rowSpan={rows.length}>{v.variant}</td><td rowSpan={rows.length}>{v.closed_trades}</td><td rowSpan={rows.length}>{v.open}</td><td rowSpan={rows.length}>{v.unfilled}</td></>}
            <td>{name}</td><td>{get(v.gross!)}</td><td>{get(v.net_1bp!)}</td><td>{get(v.net_2bp!)}</td></tr>
        )) : (
          <tr key={v.variant}><td>{v.variant}</td><td>{v.closed_trades}</td><td>{v.open}</td><td>{v.unfilled}</td><td colSpan={4}>Too few trades: figures appear at {view.min_trades}; review at {view.review_at}.</td></tr>
        )))}</tbody>
      </table>
      {view.latest.length > 0 && (
        <details><summary>Latest signals</summary>
          <table className="crypto-table"><thead><tr><th>Signal (IST)</th><th>Target</th><th>Status</th><th>Entry level</th><th>Fill</th><th>Stop</th><th>Exit</th><th>Gross bps</th><th>Net bps (1 bp)</th><th>R</th></tr></thead>
            <tbody>{view.latest.map((s) => <tr key={`${s.variant}-${s.signal_time}`}><td>{when(s.signal_time)}</td><td>{s.variant}</td><td>{s.status.replace('_', ' ')}</td><td>{num(s.entry_level, 1)}</td><td>{num(s.fill, 1)}</td><td>{num(s.stop, 1)}</td><td>{s.exit_reason ?? '—'}</td><td>{num(s.gross_bps)}</td><td>{num(s.net_bps_1)}</td><td>{num(s.r)}</td></tr>)}</tbody></table>
        </details>
      )}
      <p className="crypto-sub">{view.disclaimer}</p>
    </section>
  );
}

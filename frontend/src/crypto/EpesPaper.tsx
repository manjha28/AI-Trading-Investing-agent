import { useEffect, useState } from 'react';
import { apiRequest } from '../api';
import { messageOf } from './cryptoApi';

type Exit = { exit: string; closed: number; open: number; gross_bps?: number; net_bps?: number; win_pct?: number };
type View = { label: string; code_hash: string; frozen_on: string; rule: string; summary: { events: number; coins_with_events: number; entries: number; by_exit: Exit[] }; disclaimer: string };

/** EPES version A on paper, before any research verdict. No live switch; it can send nothing. */
export function EpesPaper() {
  const [view, setView] = useState<View | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    apiRequest<View>('/crypto-delta/epes-paper').then((v) => setView(v && v.summary && Array.isArray(v.summary.by_exit) ? v : null)).catch((e) => setError(messageOf(e)));
  }, []);
  if (error) return <p role="alert" className="crypto-error">EPES test: {error}</p>;
  if (!view) return null;
  const s = view.summary;
  const show = (v: number | undefined) => (v === undefined ? 'too few' : v.toFixed(2));
  return (
    <section className="crypto-frozen" aria-label="EPES paper test">
      <h3>EPES version A <span className="chip">Paper only · no verdict yet</span></h3>
      <p className="crypto-sub">{view.label} · frozen {view.frozen_on} · code {view.code_hash}. {view.rule}</p>
      <p>Pump events {s.events} on {s.coins_with_events} coins · version A entries {s.entries}. The strict score needs 70 of at most 75 points, so entries may be rare or never come.</p>
      <table className="crypto-table"><thead><tr><th>Exit rule</th><th>Closed</th><th>Open</th><th>Gross bps</th><th>Net bps</th><th>Win %</th></tr></thead>
        <tbody>{s.by_exit.map((e) => <tr key={e.exit}><td>{e.exit}</td><td>{e.closed}</td><td>{e.open}</td><td>{show(e.gross_bps)}</td><td>{show(e.net_bps)}</td><td>{e.win_pct ?? 'too few'}</td></tr>)}</tbody></table>
      <p className="crypto-sub">Figures appear at 30 closed trades for an exit rule. {view.disclaimer}</p>
    </section>
  );
}

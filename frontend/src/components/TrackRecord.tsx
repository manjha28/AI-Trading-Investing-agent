import { useEffect, useState } from 'react';
import { apiRequest } from '../api';

type Stats = { trades: number; hit_rate: number | null; hit_ci95: (number | null)[]; net_r: number | null; net_r_ci95: (number | null)[] };
type Block = { all: Stats; band_separation?: { separating: boolean } };
type Report = { available: boolean; message?: string; as_of?: string; short_horizon?: { observations: number; first_signal: string | null; by_horizon: Record<string, Record<string, Block>> } };

export const ENOUGH_TRADES = 100;                       // the bar the project uses before a hit rate is called measured
const NAMES: Record<string, string> = { swing: 'Swing', positional: 'Positional' };
const pct = (x: number | null | undefined) => (x === null || x === undefined ? '—' : `${Math.round(x * 100)}%`);
const interval = (s: Stats) => (s.hit_ci95[0] === null || s.hit_ci95[1] === null ? '' : ` (95% range ${pct(s.hit_ci95[0])}–${pct(s.hit_ci95[1])})`);

/** One honest line per horizon on how past buy verdicts actually played out. Under 100 resolved trades it says so, and never presents a rate as proven. */
export function TrackRecord() {
  const [rep, setRep] = useState<Report | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let active = true;
    apiRequest<Report>('/research/forward-record').then((d) => { if (active) setRep(d); }).catch(() => { if (active) setFailed(true); });
    return () => { active = false; };
  }, []);
  const open = () => { window.location.hash = '#forward-record'; window.location.reload(); };
  if (failed) return <p className="track-record" role="status">Track record is unavailable right now.</p>;
  if (!rep) return null;
  if (!rep.available || !rep.short_horizon) return <p className="track-record" role="status"><b>Track record:</b> {rep.message ?? 'none yet'}. It starts once the first recommendations have had time to play out.</p>;
  const lines = Object.keys(NAMES).map((h) => ({ h, s: rep.short_horizon?.by_horizon[h]?.episodes?.all })).filter((x): x is { h: string; s: Stats } => !!x.s);
  return (
    <div className="track-record" role="status">
      <b>Track record</b> <small>since {rep.short_horizon.first_signal ?? '—'} · Decision support, not investment advice</small>
      <ul>{lines.map(({ h, s }) => (
        <li key={h}>
          <span>{NAMES[h]}</span>
          {s.trades === 0 ? <span>no buy verdict has resolved yet</span> : (
            <span>{s.trades} resolved · first target reached before the stop in {pct(s.hit_rate)}{interval(s)}{s.trades < ENOUGH_TRADES ? ` · too few to judge (needs ${ENOUGH_TRADES})` : ''}</span>)}
        </li>))}</ul>
      <button type="button" className="text-button" onClick={open}>Full record and calibration</button>
    </div>
  );
}

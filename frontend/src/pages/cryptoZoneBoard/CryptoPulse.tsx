import { useEffect, useMemo, useState } from 'react';
import type { FlowCard } from './types';
import { useSvgFont } from '../zoneBoard/types';

/** Crypto's own "Market pulse", built for a 24/7 market - NOT a port of the equity ZonePulse. Equity's
 * Flow replays an intraday grid of minutes FROM THE SESSION OPEN, because equity has a session open to
 * anchor to; crypto has none (it never closes), so there is no "move from open" and no fixed intraday
 * grid to replay. What crypto genuinely has instead: a rolling 24-hour window on a continuous UTC clock
 * (`change_24h_pct` / `path_24h`, the same "price vs 24h ago" convention every crypto venue quotes), so
 * the two views here are:
 *   - Dots: every leader/laggard as a dot on a 24h-change axis (same interaction model as equity's Swarm -
 *     hover/click to pick, off-scale arrows - but the axis is wider because crypto majors routinely move
 *     5-10x more than an NSE stock in a day, and the dots are UTC/24h-change, not minutes-from-open).
 *   - Flow replay: the last 24h of each leader/laggard's path replayed on a UTC clock (not session minutes),
 *     scrubbing by elapsed hours into the rolling window rather than by a fixed exchange time.
 * Same SVG visual language and the same zoneBoard.css classes as equity (zb-swarm, zb-flow, zb-pick, .fl
 * animated strings) so it still reads as part of one app; no session-specific math is reused. */

const signed = (v: number | null | undefined) => (v == null ? '—' : `${v >= 0 ? '+' : ''}${v.toFixed(2)}%`);
const AXIS = 15;                                                 // 24h-change strip: wider than equity's +/-4% from-open axis - majors routinely move this much in a day
const clamp = (x: number, m: number) => Math.max(-m, Math.min(m, x));

type Point = { symbol: string; pct: number };

function Swarm({ points, onSelect }: { points: Point[]; onSelect?: (symbol: string) => void }) {
  const [pick, setPick] = useState<string | null>(null);
  const W = 900, H = 150, x0 = 40, x1 = 860, axis = 112, R = 4.2, GAP = 9.5, ARROW = 6;
  const font = useSvgFont(W);
  const X = (p: number) => x0 + ((clamp(p, AXIS) + AXIS) / (2 * AXIS)) * (x1 - x0);
  const bins: Record<number, number> = {};
  const dots = [...points].sort((a, b) => a.pct - b.pct).map((p) => {
    const k = Math.round(p.pct / (AXIS * 0.028));
    bins[k] = (bins[k] ?? 0) + 1;
    return { ...p, cy: axis - 8 - (bins[k] - 1) * GAP, offscale: Math.abs(p.pct) > AXIS };
  });
  const chosen = dots.find((d) => d.symbol === pick) ?? null;
  const pickText = chosen ? `${chosen.symbol}  ${signed(chosen.pct)} · 24h` : 'Select a dot to see the coin';
  const select = (symbol: string) => { setPick(symbol); onSelect?.(symbol); };
  return (
    <div className="zb-scroll">
      <svg className="zb-swarm" ref={font.ref} style={font.style} viewBox={`0 0 ${W} ${H}`} role="img" aria-label="Today's leaders and laggards as dots at their 24-hour change, from minus 15 to plus 15 percent. Select a dot to read its exact change, or if it is off the +/-15% scale.">
        <text x={x0} y={18} className="zb-pick">{pickText}</text>
        <text x={x1} y={18} textAnchor="end">filled dot = up vs 24h ago · ring = down vs 24h ago · arrow = off the +/-15% scale</text>
        <line x1={x0} x2={x1} y1={axis} y2={axis} stroke="var(--border-strong)" strokeWidth={1.5} />
        <line x1={X(0)} x2={X(0)} y1={26} y2={axis} stroke="var(--border)" strokeDasharray="3 4" />
        {[-15, -10, -5, 0, 5, 10, 15].map((t) => <g key={t}><line x1={X(t)} x2={X(t)} y1={axis} y2={axis + 5} stroke="var(--text-muted)" /><text x={X(t)} y={axis + 22} textAnchor="middle">{t > 0 ? '+' : ''}{t}%</text></g>)}
        {dots.map((d) => (
          <g key={d.symbol} role="button" tabIndex={0} aria-label={`${d.symbol} ${signed(d.pct)}${d.offscale ? ', off the plus or minus 15 percent scale' : ''}`} style={{ cursor: 'pointer' }}
            onClick={() => select(d.symbol)} onMouseEnter={() => setPick(d.symbol)} onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') select(d.symbol); }}>
            <title>{`${d.symbol} ${signed(d.pct)}`}</title>
            {d.offscale && <polygon points={d.pct > 0 ? `${X(d.pct) + ARROW + 1},${d.cy} ${X(d.pct) + 2},${d.cy - ARROW / 1.6} ${X(d.pct) + 2},${d.cy + ARROW / 1.6}` : `${X(d.pct) - ARROW - 1},${d.cy} ${X(d.pct) - 2},${d.cy - ARROW / 1.6} ${X(d.pct) - 2},${d.cy + ARROW / 1.6}`}
              fill={d.pct >= 0 ? 'var(--positive)' : 'var(--negative)'} opacity={pick && d.symbol !== pick ? 0.45 : 0.9} />}
            <circle cx={X(d.pct)} cy={d.cy} r={d.symbol === pick ? R + 2 : R} fill={d.pct >= 0 ? 'var(--positive)' : 'none'} opacity={pick && d.symbol !== pick ? 0.45 : 0.9}
              stroke={d.symbol === pick ? 'var(--text)' : d.pct >= 0 ? 'none' : 'var(--negative)'} strokeWidth={d.symbol === pick ? 1.5 : 1.6} />
          </g>
        ))}
      </svg>
    </div>
  );
}

const HOUR_MS = 3_600_000;

/** Rolling 24h flow replay on a continuous UTC clock. `cards[*].path` is each coin's own last-24h series
 * (5m candles, built server-side against its own "now" at build time) - there is no shared session grid
 * to index into, so time here is "hours ago" (0 = 24h ago, 24 = now), not a fixed array index. */
function Flow({ cards }: { cards: FlowCard[] }) {
  const font = useSvgFont(900);
  const series = useMemo(() => cards.map((c) => ({
    symbol: c.symbol, change: c.change_24h_pct,
    pts: c.path.filter((p) => p.pct !== null).map((p) => ({ hoursAgo24: 24 - (Date.now() - Date.parse(p.t)) / HOUR_MS, pct: p.pct as number })),
  })).filter((s) => s.pts.length > 1), [cards]);
  const lastHour = useMemo(() => series.reduce((m, s) => Math.max(m, s.pts[s.pts.length - 1]?.hoursAgo24 ?? 0), 0), [series]);
  const [h, setH] = useState(lastHour);
  const [playing, setPlaying] = useState(false);
  useEffect(() => { setH(lastHour); }, [lastHour]);
  useEffect(() => {
    if (!playing) return undefined;
    const id = window.setInterval(() => setH((cur) => Math.min(lastHour, cur + 0.2)), 70);
    return () => window.clearInterval(id);
  }, [playing, lastHour]);
  useEffect(() => { if (playing && h >= lastHour) setPlaying(false); }, [playing, h, lastHour]);

  const H = 560, x0 = 56, x1 = 640, cx = 694, cw = 196, y0 = H / 2;
  const maxAbs = useMemo(() => Math.max(4, ...series.flatMap((s) => s.pts.map((p) => Math.abs(p.pct)))), [series]);
  const X = (hoursAgo: number) => x0 + (Math.max(0, Math.min(24, hoursAgo)) / 24) * (x1 - x0);
  const Y = (v: number) => y0 - (clamp(v, maxAbs) / maxAbs) * (H / 2 - 18);
  const atH = (pts: { hoursAgo24: number; pct: number }[], at: number) => {
    let last: number | null = null;
    for (const p of pts) { if (p.hoursAgo24 > at) break; last = p.pct; }
    return last;
  };
  const view = useMemo(() => {
    const at = series.map((s) => ({ ...s, v: atH(s.pts, h) })).filter((s) => s.v !== null) as { symbol: string; change: number | null; pts: { hoursAgo24: number; pct: number }[]; v: number }[];
    const rk = [...at].sort((a, b) => b.v - a.v);
    const d = (s: { pts: { hoursAgo24: number; pct: number }[] }) => s.pts.filter((p) => p.hoursAgo24 <= h).map((p) => `${X(p.hoursAgo24).toFixed(1)},${Y(p.pct).toFixed(1)}`).map((s2, i) => `${i ? 'L' : 'M'}${s2}`).join('');
    return { rk, at, d, win: rk.slice(0, 10), los: rk.slice(-10).reverse() };
  }, [series, h]);
  const link = (a: number, b: number, cy: number) => `M${a.toFixed(1)},${b.toFixed(1)} C${(a + 46).toFixed(1)},${b.toFixed(1)} ${cx - 46},${cy} ${cx},${cy}`;
  const card = (s: { symbol: string; v: number }, cy: number, up: boolean) => {
    const path = link(X(h), Y(s.v), cy);
    const col = up ? 'var(--positive)' : 'var(--negative)';
    return (
      <g key={s.symbol}>
        <path d={path} fill="none" stroke={col} strokeOpacity={0.5} />
        <path className={`fl ${up ? 'up' : 'dn'}`} d={path} />
        <rect x={cx} y={cy - 11} width={cw} height={22} rx={5} fill="var(--surface-1)" stroke={col} strokeOpacity={0.7} />
        <text x={cx + 8} y={cy + 3.5} fill="var(--text)" fontWeight={600}>{s.symbol}</text>
        <text x={cx + cw - 8} y={cy + 3.5} textAnchor="end" fill={col}>{signed(s.v)}</text>
      </g>
    );
  };
  const clockLabel = (hoursAgo: number) => {
    const t = new Date(Date.now() - (lastHour - hoursAgo) * HOUR_MS);
    return `${new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'UTC' }).format(t)} UTC`;
  };
  return (
    <div className="zb-flow">
      <div className="zb-scroll"><svg ref={font.ref} style={font.style} viewBox={`0 0 900 ${H}`} role="img" aria-label="Each leader or laggard's rolling 24-hour change as a string on a continuous UTC clock; the strongest and weakest strings flow into ranked cards on the right">
        {[-maxAbs, -maxAbs / 2, 0, maxAbs / 2, maxAbs].map((g) => <g key={g}><line x1={x0} x2={x1} y1={Y(g)} y2={Y(g)} stroke="var(--border)" strokeWidth={g === 0 ? 1.4 : 1} strokeDasharray={g === 0 ? undefined : '2 4'} /><text x={x0 - 6} y={Y(g) + 3} textAnchor="end">{g > 0 ? '+' : ''}{g.toFixed(0)}%</text></g>)}
        {[0, 6, 12, 18, 24].map((hr) => <text key={hr} x={X(hr)} y={H - 4} textAnchor="middle">{hr === 24 ? 'now' : `-${24 - hr}h`}</text>)}
        {view.at.map((s) => <path key={s.symbol} d={view.d(s)} fill="none" stroke={s.v >= 0 ? 'var(--positive)' : 'var(--negative)'} strokeOpacity={0.24} strokeWidth={0.8} />)}
        {[...new Map([...view.rk.slice(0, 10), ...view.rk.slice(-10)].map((s) => [s.symbol, s])).values()].map((s) => <path key={`f${s.symbol}`} className={`fl ${s.v >= 0 ? 'up' : 'dn'}`} d={view.d(s)} />)}
        {view.win.map((s, i) => card(s, 20 + i * 27, true))}
        {view.los.map((s, i) => card(s, H - 20 - i * 27, false))}
        <line x1={X(h)} x2={X(h)} y1={8} y2={H - 14} stroke="var(--text-faint)" strokeDasharray="3 3" />
        <circle cx={x0} cy={y0} r={4} fill="var(--accent)" />
      </svg></div>
      <div className="zb-ctl">
        <button type="button" onClick={() => { if (!playing && h >= lastHour) setH(0); setPlaying((p) => !p); }}>{playing ? 'Pause' : 'Play replay'}</button>
        <input type="range" min={0} max={lastHour} step={0.1} value={h} aria-label="Replay time" onChange={(e) => { setPlaying(false); setH(Number(e.target.value)); }} />
        <span>Replay to {clockLabel(h)}</span>
      </div>
      <p className="zb-sub zb-ctl">Each string is one coin's rolling change vs its own price 24 hours before - the same reference every crypto venue quotes, not a session open (crypto has none). From completed {'5m'} candles. Beads move along the 10 strongest and 10 weakest strings into ranked cards, which re-rank as the clock moves. A coin with no candle yet at that point in its own 24h window is left out until it has one.</p>
    </div>
  );
}

export function CryptoPulse({ leaders, laggards }: { leaders: FlowCard[]; laggards: FlowCard[] }) {
  const [view, setView] = useState<'dots' | 'flow'>('dots');
  const cards = useMemo(() => [...leaders, ...laggards], [leaders, laggards]);
  const points = useMemo(() => cards.filter((c) => c.change_24h_pct !== null).map((c) => ({ symbol: c.symbol, pct: c.change_24h_pct as number })), [cards]);
  const up = points.filter((p) => p.pct >= 0).length;
  const down = points.length - up;
  if (cards.length === 0) return null;
  return (
    <section className="zb-panel" aria-label="24h pulse">
      <div className="zb-pulse-top">
        <div><span className="zb-lab">Top laggard</span><div className="zb-big neg">{laggards[0] ? `${laggards[0].symbol} ${signed(laggards[0].change_24h_pct)}` : '—'}</div><small className="zb-rule">vs price 24h ago</small></div>
        <div><span className="zb-lab">Top leader</span><div className="zb-big pos">{leaders[0] ? `${leaders[0].symbol} ${signed(leaders[0].change_24h_pct)}` : '—'}</div><small className="zb-rule">vs price 24h ago</small></div>
        <div className="zb-seg" role="group" aria-label="Pulse view">
          <button type="button" aria-pressed={view === 'dots'} onClick={() => setView('dots')}>Dots</button>
          <button type="button" aria-pressed={view === 'flow'} onClick={() => setView('flow')}>Flow replay</button>
        </div>
        <div className="zb-counts"><div><span className="zb-lab">Up 24h</span><b className="pos">{up}</b></div><div><span className="zb-lab">Down 24h</span><b className="neg">{down}</b></div></div>
      </div>
      {view === 'dots' ? <Swarm points={points} /> : <Flow cards={cards} />}
    </section>
  );
}

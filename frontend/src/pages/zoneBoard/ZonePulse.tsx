import { useEffect, useId, useMemo, useState } from 'react';
import type { Board, Pulse, SectorRow } from './types';
import { signed, useSvgFont } from './types';

const AXIS = 4;                                                  // the strip spans -4% .. +4%
const clamp = (x: number, m: number) => Math.max(-m, Math.min(m, x));

function Swarm({ points, onSelect, noZoneSymbol }: { points: Pulse['points']; onSelect?: (symbol: string) => void; noZoneSymbol?: string | null }) {
  const [pick, setPick] = useState<string | null>(null);
  const W = 900, H = 150, x0 = 40, x1 = 860, axis = 112, R = 4.2, GAP = 9.5, ARROW = 6;
  const font = useSvgFont(W);
  const X = (p: number) => x0 + ((clamp(p, AXIS) + AXIS) / (2 * AXIS)) * (x1 - x0);
  const bins: Record<number, number> = {};
  const dots = [...points].sort((a, b) => a.pct - b.pct).map((p) => {
    const k = Math.round(p.pct / 0.11);
    bins[k] = (bins[k] ?? 0) + 1;
    return { ...p, cy: axis - 8 - (bins[k] - 1) * GAP, offscale: Math.abs(p.pct) > AXIS };   // dots stack upward from the axis, so none sits on a label
  });
  const chosen = dots.find((d) => d.symbol === pick) ?? null;
  const pickText = noZoneSymbol ? `${noZoneSymbol}  No zone today` : chosen ? `${chosen.symbol}  ${signed(chosen.pct)}` : 'Select a dot to see the stock';
  const select = (symbol: string) => { setPick(symbol); onSelect?.(symbol); };
  return (
    <div className="zb-scroll">
      <svg className="zb-swarm" ref={font.ref} style={font.style} viewBox={`0 0 ${W} ${H}`} role="img" aria-label="Every stock in the universe as a dot at its move from the day's open, from minus 4 to plus 4 percent. Select a dot to open its card and chart, or to read its true move if it is off the +/-4% scale.">
        <text x={x0} y={18} className="zb-pick">{pickText}</text>
        <text x={x1} y={18} textAnchor="end">filled dot = up from open · ring = down from open · arrow = off the +/-4% scale</text>
        <line x1={x0} x2={x1} y1={axis} y2={axis} stroke="var(--border-strong)" strokeWidth={1.5} />
        <line x1={X(0)} x2={X(0)} y1={26} y2={axis} stroke="var(--border)" strokeDasharray="3 4" />
        {[-4, -3, -2, -1, 0, 1, 2, 3, 4].map((t) => <g key={t}><line x1={X(t)} x2={X(t)} y1={axis} y2={axis + 5} stroke="var(--text-muted)" /><text x={X(t)} y={axis + 22} textAnchor="middle">{t > 0 ? '+' : ''}{t}%</text></g>)}
        {dots.map((d) => (
          <g key={d.symbol} role="button" tabIndex={0} aria-label={`${d.symbol} ${signed(d.pct)}${d.offscale ? ', off the plus or minus 4 percent scale' : ''}`} style={{ cursor: 'pointer' }}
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

function Flow({ paths, grid }: { paths: Board['paths']; grid: string[] }) {
  const T = grid.length;
  const font = useSvgFont(900);
  const clipId = useId();
  const lastIdx = useMemo(() => paths.reduce((m, p) => { for (let i = p.p.length - 1; i >= 0; i -= 1) if (p.p[i] !== null) return Math.max(m, i); return m; }, 0), [paths]);
  const [t, setT] = useState(lastIdx);
  const [playing, setPlaying] = useState(false);
  useEffect(() => { setT(lastIdx); }, [lastIdx]);
  useEffect(() => {
    if (!playing) return undefined;
    const id = window.setInterval(() => setT((cur) => Math.min(lastIdx, cur + 3)), 70);
    return () => window.clearInterval(id);
  }, [playing, lastIdx]);
  useEffect(() => { if (playing && t >= lastIdx) setPlaying(false); }, [playing, t, lastIdx]);

  const H = 560, x0 = 56, x1 = 640, cx = 694, cw = 196, y0 = H / 2;
  const X = (i: number) => x0 + (i / Math.max(1, T - 1)) * (x1 - x0);
  const Y = (v: number) => y0 - (clamp(v, 4.2) / 4.2) * (H / 2 - 18);

  // Each stock's FULL path string, built once per `paths` change - independent of the scrub time `t`. The
  // visible portion up to `t` is revealed with a single clip rect (x <= X(t)) rather than re-slicing and
  // rebuilding every stock's path string on every animation tick: that per-frame rebuild across the whole
  // universe was the actual cost that made this animation hang (paired with the backend's paths-payload
  // trim in zone_board.py). X is strictly increasing in index, so clipping by x is exactly equivalent to
  // truncating the point list at index t.
  const fullPaths = useMemo(() => new Map(paths.map((p) => {
    const pts = p.p.map((v, i) => (v === null ? null : `${X(i).toFixed(1)},${Y(v).toFixed(1)}`)).filter((s): s is string => s !== null);
    return [p.symbol, pts.map((s, i) => `${i ? 'L' : 'M'}${s}`).join('')] as const;
  })), [paths]);
  const view = useMemo(() => {
    const at = paths.filter((p) => p.p[t] !== null && p.p[t] !== undefined);
    const rk = [...at].sort((a, b) => (b.p[t] as number) - (a.p[t] as number));
    const d = (p: Board['paths'][number]) => fullPaths.get(p.symbol) ?? '';
    return { rk, at, d, win: rk.slice(0, 10), los: rk.slice(-10).reverse() };
  }, [paths, t, fullPaths]);
  const link = (a: number, b: number, cy: number) => `M${a.toFixed(1)},${b.toFixed(1)} C${(a + 46).toFixed(1)},${b.toFixed(1)} ${cx - 46},${cy} ${cx},${cy}`;
  const card = (p: Board['paths'][number], cy: number, up: boolean) => {
    const v = p.p[t] as number;
    const path = link(X(t), Y(v), cy);
    const col = up ? 'var(--positive)' : 'var(--negative)';
    return (
      <g key={p.symbol}>
        <path d={path} fill="none" stroke={col} strokeOpacity={0.5} />
        <path className={`fl ${up ? 'up' : 'dn'}`} d={path} />
        <rect x={cx} y={cy - 11} width={cw} height={22} rx={5} fill="var(--surface-1)" stroke={col} strokeOpacity={0.7} />
        <text x={cx + 8} y={cy + 3.5} fill="var(--text)" fontWeight={600}>{p.symbol}</text>
        <text x={cx + cw - 8} y={cy + 3.5} textAnchor="end" fill={col}>{signed(v)}</text>
      </g>
    );
  };
  return (
    <div className="zb-flow">
      <div className="zb-scroll"><svg ref={font.ref} style={font.style} viewBox={`0 0 900 ${H}`} role="img" aria-label="Each stock's move from the previous session's close as a string; the strongest and weakest strings flow into ranked cards on the right">
        {[-4, -2, 0, 2, 4].map((g) => <g key={g}><line x1={x0} x2={x1} y1={Y(g)} y2={Y(g)} stroke="var(--border)" strokeWidth={g === 0 ? 1.4 : 1} strokeDasharray={g === 0 ? undefined : '2 4'} /><text x={x0 - 6} y={Y(g) + 3} textAnchor="end">{g > 0 ? '+' : ''}{g}%</text></g>)}
        {grid.map((label, i) => (label.endsWith(':15') && i % 60 === 0 ? <text key={label} x={X(i)} y={H - 4} textAnchor="middle">{label}</text> : null))}
        <defs><clipPath id={clipId}><rect x={0} y={0} width={X(t)} height={H} /></clipPath></defs>
        <g clipPath={`url(#${clipId})`}>
          {view.at.map((p) => <path key={p.symbol} d={view.d(p)} fill="none" stroke={(p.p[t] as number) >= 0 ? 'var(--positive)' : 'var(--negative)'} strokeOpacity={0.24} strokeWidth={0.8} />)}
          {[...view.rk.slice(0, 20), ...view.rk.slice(-20)].map((p) => <path key={`f${p.symbol}`} className={`fl ${(p.p[t] as number) >= 0 ? 'up' : 'dn'}`} d={view.d(p)} />)}
        </g>
        {view.win.map((p, i) => card(p, 20 + i * 27, true))}
        {view.los.map((p, i) => card(p, H - 20 - i * 27, false))}
        <line x1={X(t)} x2={X(t)} y1={8} y2={H - 14} stroke="var(--text-faint)" strokeDasharray="3 3" />
        <circle cx={x0} cy={y0} r={4} fill="var(--accent)" />
      </svg></div>
      <div className="zb-ctl">
        <button type="button" onClick={() => { if (!playing && t >= lastIdx) setT(0); setPlaying((p) => !p); }}>{playing ? 'Pause' : 'Play replay'}</button>
        <input type="range" min={0} max={lastIdx} value={t} aria-label="Replay time" onChange={(e) => { setPlaying(false); setT(Number(e.target.value)); }} />
        <span>Replay to {grid[t] ?? '—'} IST</span>
      </div>
      <p className="zb-sub zb-ctl">Each string is one stock's move from the previous session's close (the same reference a broker terminal shows), from completed 1-minute candles (a minute with no trade carries the last close). A stock with no stored previous close yet falls back to its move from today's open. Beads move along the 20 strongest and 20 weakest strings into the 10 top and 10 bottom ranked cards, which re-rank at the replay time. Stocks with no candle at that time are left out.</p>
    </div>
  );
}

function SectorChip({ s }: { s: SectorRow }) {
  const filled = Math.round(s.share_up * 10);
  return (
    <div className="zb-sector">
      <b><span>{s.sector}</span><span className={(s.avg_pct ?? 0) >= 0 ? 'pos' : 'neg'}>{signed(s.avg_pct)}</span></b>
      <div className="zb-seg10" aria-hidden="true">{Array.from({ length: 10 }, (_, i) => <i key={i} className={i < filled ? 'up' : ''} />)}</div>
      <small>{s.n} stocks</small>
    </div>
  );
}

export function ZonePulse({ pulse, paths, grid, universe, heldTotal, onSelectSymbol, noZoneSymbol }: {
  pulse: Pulse; paths: Board['paths']; grid: string[]; universe?: 'all' | 'fno' | 'held'; heldTotal?: number;
  onSelectSymbol?: (symbol: string) => void; noZoneSymbol?: string | null;
}) {
  const [view, setView] = useState<'dots' | 'flow'>('dots');
  const emptyText = universe === 'held'
    ? (heldTotal ?? 0) === 0 ? 'You hold no open positions, so there is nothing to show here.' : 'Your held stocks did not pass the zone board\'s data checks (see "Hidden by data checks" below).'
    : 'No stock in this universe passed the data checks.';
  return (
    <section className="zb-panel" aria-label="Market pulse">
      <div className="zb-pulse-top">
        <div><span className="zb-lab">Lagging sector</span><div className="zb-big neg">{pulse.lagging ? `${pulse.lagging.sector} ${signed(pulse.lagging.avg_pct)}` : '—'}</div><small className="zb-rule">Sectors with 3 or more stocks</small></div>
        <div><span className="zb-lab">Leading sector</span><div className="zb-big pos">{pulse.leading ? `${pulse.leading.sector} ${signed(pulse.leading.avg_pct)}` : '—'}</div><small className="zb-rule">Sectors with 3 or more stocks</small></div>
        <div className="zb-seg" role="group" aria-label="Pulse view">
          <button type="button" aria-pressed={view === 'dots'} onClick={() => setView('dots')}>Dots</button>
          <button type="button" aria-pressed={view === 'flow'} onClick={() => setView('flow')}>Flow replay</button>
        </div>
        <div className="zb-counts"><div><span className="zb-lab">Up from open</span><b className="pos">{pulse.up}</b></div><div><span className="zb-lab">Down from open</span><b className="neg">{pulse.down}</b></div></div>
      </div>
      {pulse.total === 0 ? <p className="zb-empty">{emptyText}</p> : view === 'dots' ? <Swarm points={pulse.points} onSelect={onSelectSymbol} noZoneSymbol={noZoneSymbol} /> : <Flow paths={paths} grid={grid} />}
      <div className="zb-sectors">{pulse.sectors.map((s) => <SectorChip key={s.sector} s={s} />)}</div>
    </section>
  );
}

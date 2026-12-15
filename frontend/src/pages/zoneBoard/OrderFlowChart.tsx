import { useEffect, useMemo, useRef, useState } from 'react';
import type { Board, Card } from './types';
import { BUILD_UP_LABEL, buildUpOf, cssVar, groupIN, oiUsable, reducedMotion, shownPrice, signed } from './types';
import { useFrameLoop, useThemeTick } from './motion';

/* Order flow, as on Tredye: every stock's move through the day as one thin line, with dots moving along it, into the ranked
 * bullish and bearish tiles on the right. Lines are the stored 1-minute paths (move from the previous close); the moving dots are
 * drawing only, not data. Tiles are the board's own ranking (zone checks, then closeness in ATR, then liquidity). */

type Dir = 'bullish' | 'bearish';
type Path = Board['paths'][number];
const GROUPS: [number, number][] = [[13, 20], [8, 12], [4, 7], [1, 3]];
const COLS = [124, 150, 156, 184];
const H = 860;
const BASE_W = 1180;     // the layout's own width; a narrower panel shows it scaled down (to 72% at most) instead of scrolling
const MIN_K = 0.72;
const clamp = (x: number, a: number, b: number) => Math.max(a, Math.min(b, x));
const lastOf = (p: (number | null)[]) => { for (let i = p.length - 1; i >= 0; i -= 1) if (p[i] !== null) return p[i] as number; return null; };
const moveOf = (c: Card) => c.day_change_pct ?? c.change_pct ?? null;

type Tile = { card: Card; dir: Dir; rank: number; col: number; x: number; y: number; w: number; h: number; was: number | null };
type Line = { sym: string; up: boolean; pts: [number, number][]; conn: [number, number][] | null; full: [number, number][]; cum: number[]; len: number; tile: boolean };
type Dot = { L: Line; d: number; v: number };
type Cols = { up: string; dn: string; ink: string; mute: string; line: string };

function bez(p0: [number, number], p1: [number, number], p2: [number, number], p3: [number, number], n: number): [number, number][] {
  const o: [number, number][] = [];
  for (let i = 0; i <= n; i += 1) { const t = i / n, u = 1 - t; o.push([u * u * u * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t * t * t * p3[0], u * u * u * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t * t * t * p3[1]]); }
  return o;
}

/** The point a distance d along a line, by binary search over its cumulative lengths. */
function pointAt(L: Line, d: number): [number, number] {
  const c = L.cum; let lo = 0, hi = c.length - 1;
  while (hi - lo > 1) { const m = (lo + hi) >> 1; if (c[m] < d) lo = m; else hi = m; }
  const a = L.full[lo], b = L.full[hi], t = (d - c[lo]) / ((c[hi] - c[lo]) || 1);
  return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t];
}

function TileBody({ t, session }: { t: Tile; session: string | null }) {
  const c = t.card, mv = moveOf(c), cls = (mv ?? 0) >= 0 ? 'pos' : 'neg';
  const moved = t.was !== null && t.was !== t.rank ? <span className={`zb-mv ${t.was > t.rank ? 'pos' : 'neg'}`}>{t.was > t.rank ? '▲' : '▼'}{Math.abs(t.was - t.rank)}</span> : null;
  const oi = c.context?.oi, oiOk = c.fno && oiUsable(oi, session), bu = oiOk ? buildUpOf(mv, oi?.change_pct) : null;
  let extra: React.ReactNode = null;
  if (t.col === 1 && c.profile) {
    const p = c.profile, k = Math.max(1, Math.ceil(p.up.length / 6)), rows = Array.from({ length: Math.ceil(p.up.length / k) }, (_, i) => {
      const u = p.up.slice(i * k, i * k + k).reduce((a, b) => a + b, 0), d = p.down.slice(i * k, i * k + k).reduce((a, b) => a + b, 0);
      return { u, d };
    }).reverse();
    const mx = Math.max(1, ...rows.map((r) => r.u + r.d));
    extra = <><span className="zb-vap" aria-hidden="true">{rows.map((r, i) => <i key={i} style={{ width: `${((r.u + r.d) / mx) * 78}%` }}><b className="up" style={{ width: `${(r.u / Math.max(1, r.u + r.d)) * 100}%` }} /><b className="dn" style={{ width: `${(r.d / Math.max(1, r.u + r.d)) * 100}%` }} /></i>)}</span><span className="zb-px">₹{groupIN(shownPrice(c))}</span></>;
  } else if (t.col === 2) {
    extra = <span className={`zb-oi ${bu ?? 'NA'}`}>{!c.fno ? 'Not in F&O' : bu ? `${BUILD_UP_LABEL[bu]} ${signed(oi?.change_pct, 1)}` : 'OI —'}</span>;
  } else if (t.col === 3) {
    const ck = c.zone.checks ?? [];
    extra = <><span className="zb-mini">₹{groupIN(shownPrice(c))}</span><span className="zb-tdots">{ck.map((k) => <i key={k.key} className={k.pass === true ? 'y' : k.pass === null ? 'u' : ''} title={`${k.label}: ${k.pass === true ? 'passed' : k.pass === null ? 'unknown' : 'not passed'}`} />)}<span>{c.zone.passed ?? 0} of 5</span></span></>;
  }
  return (
    <>
      <span className="zb-th"><span className="zb-ts"><span className="zb-trk">{String(t.rank).padStart(2, '0')}</span>{c.symbol}{moved}</span><span className={`zb-tp ${cls}`}>{signed(mv)}</span></span>
      {extra}
    </>
  );
}

export function OrderFlow({ board, bull, bear, session, selected, onPick }: {
  board: Board; bull: Card[]; bear: Card[]; session: string | null; selected: string | null; onPick: (c: Card, dir: Dir) => void;
}) {
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const cvRef = useRef<HTMLCanvasElement | null>(null);
  const [{ W, k }, setSize] = useState({ W: BASE_W, k: 1 });
  const [sector, setSector] = useState<string | null>(null);
  const [side, setSide] = useState<'all' | Dir>('all');
  const [hl, setHl] = useState<string | null>(null);
  const prevRank = useRef<Map<string, number>>(new Map());
  const [was, setWas] = useState<Map<string, number>>(new Map());
  useEffect(() => {
    const el = wrapRef.current;
    if (!el || typeof ResizeObserver === 'undefined') return undefined;
    const ro = new ResizeObserver(() => {
      const avail = el.clientWidth;
      if (!avail) return;
      const next = avail >= BASE_W ? { W: avail, k: 1 } : { W: BASE_W, k: Math.max(MIN_K, avail / BASE_W) };
      setSize((cur) => (cur.W === next.W && Math.abs(cur.k - next.k) < 0.002 ? cur : next));
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  // rank changes since the previous load of the board (it reloads every minute while the market is open)
  useEffect(() => {
    const now = new Map<string, number>();
    bull.slice(0, 20).forEach((c, i) => now.set(`b:${c.symbol}`, i + 1));
    bear.slice(0, 20).forEach((c, i) => now.set(`s:${c.symbol}`, i + 1));
    setWas(prevRank.current);
    prevRank.current = now;
  }, [board.built_at]); // eslint-disable-line react-hooks/exhaustive-deps

  const sectorOf = useMemo(() => new Map([...bull, ...bear].map((c) => [c.symbol, c.sector ?? 'Unclassified'])), [bull, bear]);
  const sectors = useMemo(() => [...board.pulse.sectors].filter((s) => s.sector !== 'Unclassified').sort((a, b) => (b.median_pct ?? b.avg_pct ?? 0) - (a.median_pct ?? a.avg_pct ?? 0)), [board.pulse.sectors]);
  const geo = useMemo(() => {
    const top = 132, bot = H - 24, mid = (top + bot) / 2, gap = 12, gx0 = W - COLS.reduce((a, b) => a + b, 0) - gap * 3 - 10, bx = gx0 - 100, lx0 = 262, lx1 = bx - 40;
    return { top, bot, mid, gap, gx0, bx, lx0, lx1, fy: (p: number) => clamp(mid - (p / 6) * (mid - top), top, bot) };
  }, [W]);
  const tiles = useMemo(() => {
    const out: Tile[] = [];
    for (const [dir, list, key] of [['bullish', bull, 'b'], ['bearish', bear, 's']] as [Dir, Card[], string][]) {
      const y0 = dir === 'bullish' ? geo.top + 4 : geo.mid + 10, y1 = dir === 'bullish' ? geo.mid - 10 : geo.bot - 4, span = y1 - y0;
      GROUPS.forEach(([a, b], col) => {
        const k = b - a + 1, h = (span - (k - 1) * 6) / k, x = geo.gx0 + COLS.slice(0, col).reduce((p, q) => p + q, 0) + col * geo.gap;
        for (let r = a; r <= b; r += 1) {
          const card = list[r - 1];
          if (!card) continue;
          const i = r - a, y = dir === 'bullish' ? y0 + i * (h + 6) : y1 - (i + 1) * h - i * 6;
          out.push({ card, dir, rank: r, col, x, y, w: COLS[col], h, was: was.get(`${key}:${card.symbol}`) ?? null });
        }
      });
    }
    return out;
  }, [bull, bear, geo, was]);
  const lines = useMemo(() => {
    const tileOf = new Map(tiles.map((t) => [t.card.symbol, t]));
    const out: Line[] = [];
    for (const p of board.paths as Path[]) {
      const end = lastOf(p.p);
      if (end === null) continue;
      const n = p.p.length, pts: [number, number][] = [];
      let lastSeen = -1;
      p.p.forEach((v, i) => { if (v !== null) { pts.push([geo.lx0 + ((geo.lx1 - geo.lx0) * i) / (n - 1), geo.fy(v)]); lastSeen = i; } });
      if (lastSeen < 0) continue;
      const yt = geo.fy(end);
      pts.push([geo.bx - 14, yt]);
      const t = tileOf.get(p.symbol);
      let conn: [number, number][] | null = null;
      if (t) { const a: [number, number] = [geo.bx + 8, yt], z: [number, number] = [t.x, t.y + t.h / 2], mx = geo.bx + (t.x - geo.bx) * 0.55; conn = bez(a, [mx, yt], [mx - (t.x - geo.bx) * 0.1, z[1]], z, 30); }
      const full = conn ? [...pts, [geo.bx + 8, yt] as [number, number], ...conn] : pts;
      const cum = [0];
      for (let i = 1; i < full.length; i += 1) cum.push(cum[i - 1] + Math.hypot(full[i][0] - full[i - 1][0], full[i][1] - full[i - 1][1]));
      out.push({ sym: p.symbol, up: end >= 0, pts, conn, full, cum, len: cum[cum.length - 1], tile: !!t });
    }
    return out;
  }, [board.paths, tiles, geo]);
  const dimmed = (sym: string, up: boolean, dir?: Dir) => (side !== 'all' && (dir ? dir !== side : (side === 'bullish') !== up)) || (!!sector && (sectorOf.get(sym) ?? null) !== sector);
  const dimRef = useRef(dimmed);
  dimRef.current = dimmed;
  const hlRef = useRef<string | null>(null);
  hlRef.current = hl ?? selected;

  // colours come from the theme once, and again only when the theme changes
  const theme = useThemeTick();
  const colRef = useRef<Cols | null>(null);
  useEffect(() => {
    const v = (n: string, f: string) => cssVar(n, cvRef.current) || f;
    colRef.current = { up: v('--positive', 'rgb(25,211,138)'), dn: v('--negative', 'rgb(255,81,96)'), ink: v('--text', 'rgb(230,234,238)'), mute: v('--text-muted', 'rgb(160,173,186)'), line: v('--border', 'rgb(35,42,50)') };
  }, [theme]);

  // the moving dots keep their place along a stock's line when the board reloads, so a reload or a hover never restarts them
  const dotsRef = useRef<Dot[]>([]);
  useEffect(() => {
    const was = new Map<string, number[]>();
    for (const q of dotsRef.current) was.set(q.L.sym, [...(was.get(q.L.sym) ?? []), q.d]);
    dotsRef.current = lines.flatMap((L) => Array.from({ length: L.conn ? 3 : 1 }, (_, i) => {
      const old = was.get(L.sym)?.[i];
      return { L, d: old !== undefined ? Math.min(old, L.len) : Math.random() * L.len, v: (L.conn ? 95 : 70) + Math.random() * 70 };
    }));
  }, [lines]);

  // everything that does not move (histogram, scale, every line and connector) is drawn once per change into a cached layer
  const staticRef = useRef<HTMLCanvasElement | null>(null);
  const dprOf = () => Math.min(2, (typeof window !== 'undefined' && window.devicePixelRatio) || 1);
  const t0 = useRef(0);
  const prevT = useRef(0);
  const frame = (t: number) => {
    const cv = cvRef.current, sc = staticRef.current;
    if (!cv) return;
    const x = cv.getContext('2d');
    const c = colRef.current;
    if (!x || !c) return;
    const rm = reducedMotion(), dpr = dprOf();
    if (!t0.current) t0.current = t;
    const dt = prevT.current ? Math.min(0.05, (t - prevT.current) / 1000) : 0;
    prevT.current = t;
    x.setTransform(dpr, 0, 0, dpr, 0, 0); x.clearRect(0, 0, W, H);
    const pr = rm ? 1 : Math.min(1, (t - t0.current) / 1500), e = 1 - Math.pow(1 - pr, 3), cx = geo.lx0 - 20 + e * (W - geo.lx0 + 20);
    if (sc) { x.save(); x.beginPath(); x.rect(0, 0, cx, H); x.clip(); x.drawImage(sc, 0, 0, W, H); x.restore(); }
    const h = hlRef.current;
    if (h) { const L = lines.find((z) => z.sym === h); if (L) { x.strokeStyle = c.ink; x.lineWidth = 2; x.globalAlpha = 0.9; x.beginPath(); L.full.forEach(([a, b], i) => (i ? x.lineTo(a, b) : x.moveTo(a, b))); x.stroke(); } }
    for (const q of dotsRef.current) {
      if (!rm) q.d = (q.d + q.v * dt) % q.L.len;
      const [px, py] = pointAt(q.L, q.d);
      if (px > cx) continue;
      const on = h === q.L.sym, dm = dimRef.current(q.L.sym, q.L.up), onConn = q.L.conn && q.d > q.L.cum[q.L.pts.length];
      x.globalAlpha = dm ? 0.15 : on ? 1 : onConn ? 0.95 : 0.7; x.fillStyle = on ? c.ink : q.L.up ? c.up : c.dn;
      x.beginPath(); x.arc(px, py, on ? 2.8 : onConn ? 2.3 : 1.5, 0, 6.283); x.fill();
    }
    x.globalAlpha = 1;
  };
  const frameRef = useRef(frame);
  frameRef.current = frame;
  useFrameLoop(wrapRef, frame);

  useEffect(() => {
    const cv = cvRef.current, c = colRef.current;
    if (!cv || !c) return;
    const dpr = dprOf();
    if (cv.width !== W * dpr || cv.height !== H * dpr) { cv.width = W * dpr; cv.height = H * dpr; }
    cv.style.width = `${W}px`; cv.style.height = `${H}px`;
    const sc = staticRef.current ?? document.createElement('canvas');
    staticRef.current = sc;
    sc.width = W * dpr; sc.height = H * dpr;
    const x = sc.getContext('2d');
    if (!x) return;
    x.setTransform(dpr, 0, 0, dpr, 0, 0); x.clearRect(0, 0, W, H);
    const { up, dn, ink, mute, line } = c;
    const hist = board.pulse.histogram ?? [];
    const best = sectors[0], worst = sectors[sectors.length - 1];
    const hx0 = geo.lx0, hx1 = geo.bx + 6, n = Math.max(1, hist.length), bw = (hx1 - hx0) / n, hb = 104, mxb = Math.max(1, ...hist.map((q) => q.n));
    hist.forEach((q, i) => { x.fillStyle = q.pct < 0 ? dn : q.pct > 0 ? up : mute; x.globalAlpha = 0.85; const hh = (q.n / mxb) * 56; x.fillRect(hx0 + i * bw + 1.5, hb - hh, bw - 3, hh); });
    x.globalAlpha = 1; x.fillStyle = mute; x.font = '11px IBM Plex Mono, monospace'; x.textAlign = 'left'; x.fillText('−5% or less', hx0, hb + 14); x.textAlign = 'center'; x.fillText('0', (hx0 + hx1) / 2, hb + 14); x.textAlign = 'right'; x.fillText('+5% or more', hx1, hb + 14);
    x.textAlign = 'left'; x.fillStyle = ink; x.font = '600 13px DM Sans, sans-serif'; x.fillText('How many stocks sit at each move from the open', hx0, 22);
    x.font = '12px DM Sans, sans-serif';
    if (worst) { x.fillStyle = dn; x.fillText(`Weakest: ${worst.sector} ${signed(worst.median_pct ?? worst.avg_pct)}`, hx0, 40); }
    if (best) { x.textAlign = 'right'; x.fillStyle = up; x.fillText(`Strongest: ${best.sector} ${signed(best.median_pct ?? best.avg_pct)}`, hx1, 40); }
    x.textAlign = 'right'; x.fillStyle = ink; x.font = '600 12px DM Sans, sans-serif'; x.fillText(`▲ ${board.pulse.up} up   ▼ ${board.pulse.down} down${board.pulse.flat !== undefined ? `   ${board.pulse.flat} flat (within ±${board.pulse.flat_pct}%)` : ''}`, hx1, 60);
    x.strokeStyle = line; x.lineWidth = 1; x.setLineDash([3, 4]);
    for (const q of [-4, -2, 2, 4]) { const y = geo.fy(q); x.beginPath(); x.moveTo(geo.lx0, y); x.lineTo(geo.lx1, y); x.stroke(); }
    x.setLineDash([]); x.fillStyle = mute; x.font = '11px IBM Plex Mono, monospace'; x.textAlign = 'right';
    for (const q of [-6, -4, -2, 2, 4, 6]) x.fillText(`${q > 0 ? '+' : '−'}${Math.abs(q)}%`, geo.lx0 - 6, geo.fy(q) + 4);
    x.textAlign = 'left'; x.fillText('9:15', geo.lx0, geo.bot + 16); x.textAlign = 'right'; x.fillText('now', geo.lx1, geo.bot + 16);
    x.lineWidth = 1; x.lineJoin = 'round';
    for (const L of lines) { const d = dimRef.current(L.sym, L.up); x.strokeStyle = L.up ? up : dn; x.globalAlpha = d ? 0.05 : 0.2; x.beginPath(); L.pts.forEach(([a, b], i) => (i ? x.lineTo(a, b) : x.moveTo(a, b))); x.stroke(); }
    x.globalAlpha = 1; x.strokeStyle = ink; x.lineWidth = 1.4; x.beginPath(); x.moveTo(geo.lx0, geo.mid); x.lineTo(geo.bx + 10, geo.mid); x.stroke();
    x.fillStyle = ink; x.textAlign = 'right'; x.font = '600 11px IBM Plex Mono, monospace'; x.fillText('0', geo.lx0 - 6, geo.mid + 4);
    x.lineWidth = 1.2;
    for (const L of lines) { if (!L.conn) continue; x.strokeStyle = L.up ? up : dn; x.globalAlpha = dimRef.current(L.sym, L.up) ? 0.06 : 0.42; x.beginPath(); L.conn.forEach(([a, b], i) => (i ? x.lineTo(a, b) : x.moveTo(a, b))); x.stroke(); }
    x.globalAlpha = 1;
    frameRef.current(performance.now());
  }, [lines, geo, W, board.pulse, sectors, sector, side, theme]);
  // with reduced motion nothing loops, so a hover or a pick repaints once
  useEffect(() => { if (reducedMotion()) frameRef.current(performance.now()); }, [hl, selected]);

  const secMax = Math.max(0.01, ...sectors.map((s) => Math.abs(s.median_pct ?? s.avg_pct ?? 0)));
  return (
    <section className="zb-panel zb-of" aria-label="Order flow">
      <h3>Order flow <span>Each thin line is one stock's move from the previous close. The dots show money moving along it into the 20 best setups each side. Hover a tile to light up its path; click it to open its chart and radar.</span></h3>
      <div className="zb-of-tools">
        <div className="zb-seg" role="group" aria-label="Side">
          {(['all', 'bullish', 'bearish'] as const).map((s) => <button key={s} type="button" aria-pressed={side === s} onClick={() => setSide(s)}>{s === 'all' ? 'Both sides' : s === 'bullish' ? 'Bullish' : 'Bearish'}</button>)}
        </div>
        {sector && <button type="button" className="secondary-button" onClick={() => setSector(null)}>Clear sector: {sector}</button>}
      </div>
      <div className="zb-scroll" ref={wrapRef}>
        <div className="zb-of-fit" style={{ width: W * k, height: H * k }}>
        <div className="zb-of-box" style={{ width: W, height: H, transform: k < 1 ? `scale(${k})` : undefined }}>
          <canvas ref={cvRef} role="img" aria-label={`Intraday lines for ${lines.length} stocks flowing into ${tiles.length} ranked bullish and bearish tiles. ${board.pulse.up} stocks up and ${board.pulse.down} down.`} />
          <nav className="zb-secs" aria-label="Sectors, median move">
            <h4>Sectors, median move</h4>
            {sectors.length === 0 ? <p className="zb-empty">No sector with a known classification.</p> : sectors.map((s) => {
              const v = s.median_pct ?? s.avg_pct ?? 0;
              return (
                <button key={s.sector} type="button" className="zb-sec" aria-pressed={sector === s.sector} onClick={() => setSector((cur) => (cur === s.sector ? null : s.sector))}>
                  <span className="zb-sec-r"><span>{s.sector}</span><span className={v >= 0 ? 'pos' : 'neg'}>{signed(s.median_pct ?? s.avg_pct)}</span></span>
                  <span className="zb-sec-b"><i className={v >= 0 ? 'up' : 'dn'} style={{ width: `${(Math.abs(v) / secMax) * 100}%` }} /></span>
                  <small>{s.n} stocks · {Math.round(s.share_up * 100)}% up</small>
                </button>
              );
            })}
          </nav>
          {tiles.map((t, i) => (
            <button key={`${t.dir}:${t.card.symbol}`} type="button"
              className={`zb-tile k${t.col} ${t.dir === 'bullish' ? 'bull' : 'bear'}${dimmed(t.card.symbol, t.dir === 'bullish', t.dir) ? ' dim' : ''}${selected === t.card.symbol ? ' on' : ''}`}
              style={{ left: t.x, top: t.y, width: t.w, height: t.h, animationDelay: `${0.75 + t.col * 0.16 + (i % 8) * 0.03}s` }}
              onMouseEnter={() => setHl(t.card.symbol)} onMouseLeave={() => setHl(null)} onFocus={() => setHl(t.card.symbol)} onBlur={() => setHl(null)}
              onClick={() => onPick(t.card, t.dir)}
              aria-label={`${t.card.symbol}, rank ${t.rank} ${t.dir}, ${signed(moveOf(t.card))}`}>
              <TileBody t={t} session={session} />
            </button>
          ))}
        </div>
        </div>
      </div>
      <div className="zb-of-legend"><span><i className="up" />Bullish line and tile</span><span><i className="dn" />Bearish</span><span>Ranks 1 to 3: the 5 zone checks (filled = passed, dashed = unknown)</span><span>Ranks 4 to 7: futures OI build-up</span><span>Ranks 8 to 12: today's volume at price, with last price</span><span>The moving dots are drawing only, not data.</span></div>
    </section>
  );
}

function Ring({ v, up }: { v: number | null; up: boolean }) {
  const C = 2 * Math.PI * 25;
  const ref = useRef<SVGCircleElement | null>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el) return undefined;
    const id = window.requestAnimationFrame(() => window.requestAnimationFrame(() => { el.style.strokeDashoffset = String(C * (1 - (v ?? 0) / 100)); }));
    return () => window.cancelAnimationFrame(id);
  }, [v, C]);
  return (
    <span className="zb-ring" aria-label={v === null ? 'Flow strength unknown' : `Flow strength ${v} of 100`}>
      <svg width="62" height="62" viewBox="0 0 62 62" aria-hidden="true"><circle className="tr" cx="31" cy="31" r="25" /><circle ref={ref} className={`fg ${up ? 'up' : 'dn'}`} cx="31" cy="31" r="25" strokeDasharray={C} strokeDashoffset={C} /></svg>
      <b>{v ?? '—'}</b>
    </span>
  );
}

function Spark({ path, card, up }: { path: (number | null)[] | undefined; card: Card; up: boolean }) {
  const pts = (path ?? []).map((v, i) => [i, v] as const).filter((q): q is readonly [number, number] => q[1] !== null);
  if (pts.length < 2) return <p className="zb-mini">— No minute path stored.</p>;
  const n = (path ?? []).length, lo = Math.min(...pts.map((q) => q[1])), hi = Math.max(...pts.map((q) => q[1])), W = 300, Hh = 64;
  const y = (v: number) => 4 + (1 - (v - lo) / (hi - lo || 1)) * (Hh - 8);
  return (
    <svg className="zb-spark2" viewBox={`0 0 ${W} ${Hh}`} preserveAspectRatio="none" role="img" aria-label={`${card.symbol} move through the day, from ${signed(pts[0][1])} to ${signed(pts[pts.length - 1][1])} against the previous close`}>
      {lo < 0 && hi > 0 && <line x1={0} x2={W} y1={y(0)} y2={y(0)} className="zb-spark-zero" />}
      <polyline className={up ? 'up' : 'dn'} points={pts.map(([i, v]) => `${((i / (n - 1)) * W).toFixed(1)},${y(v).toFixed(1)}`).join(' ')} />
    </svg>
  );
}

export function Leaders({ board, bull, bear, session, selected, onPick }: { board: Board; bull: Card[]; bear: Card[]; session: string | null; selected: string | null; onPick: (c: Card, dir: Dir) => void }) {
  const paths = useMemo(() => new Map(board.paths.map((p) => [p.symbol, p.p])), [board.paths]);
  const top = [...bull.slice(0, 3).map((c, i) => ({ c, dir: 'bullish' as Dir, rank: i + 1 })), ...bear.slice(0, 3).map((c, i) => ({ c, dir: 'bearish' as Dir, rank: i + 1 }))];
  if (!top.length) return null;
  return (
    <section className="zb-panel" aria-label="Leaders">
      <h3>Leaders <span>Top 3 each side. The ring is flow strength, 0 to 100: move in daily ATRs, the estimated buy share and the gap from VWAP, each ranked against the rest of its side.</span></h3>
      <div className="zb-heroes">
        {top.map(({ c, dir, rank }, i) => {
          const up = dir === 'bullish', mv = moveOf(c), oi = c.context?.oi, oiOk = c.fno && oiUsable(oi, session), bu = oiOk ? buildUpOf(mv, oi?.change_pct) : null;
          return (
            <button key={`${dir}:${c.symbol}`} type="button" className={`zb-hero ${up ? 'bull' : 'bear'}${selected === c.symbol ? ' sel' : ''}`} style={{ animationDelay: `${i * 0.07}s` }} onClick={() => onPick(c, dir)}>
              <span className="zb-hh"><span className="zb-av" aria-hidden="true">{c.symbol.slice(0, 2)}</span><span className="zb-hnm"><b>{c.symbol}</b><span>{c.sector ?? 'Unclassified'} · ₹{groupIN(shownPrice(c))}</span></span><span className={`zb-pill ${up ? 'bullish' : 'bearish'}`}>{up ? 'BULLISH' : 'BEARISH'}</span></span>
              <span className="zb-hrow"><Ring v={c.flow_strength ?? null} up={up} /><span className="zb-hinfo"><span className={`zb-hbig ${(mv ?? 0) >= 0 ? 'pos' : 'neg'}`}>{signed(mv)}</span>
                <span className="zb-mini">Rank {rank} · {c.zone.passed ?? 0} of 5 zone checks · {c.context?.depth?.current && c.context.depth.buy_share !== null ? `order book ${Math.round(c.context.depth.buy_share * 100)}% buy` : `buy share about ${c.buy_share === null || c.buy_share === undefined ? '—' : `${Math.round(c.buy_share)}%`} (estimate)`}</span>
                <span className={`zb-oi ${bu ?? 'NA'}`}>{!c.fno ? 'Not in F&O' : bu ? `${BUILD_UP_LABEL[bu]} · OI ${signed(oi?.change_pct, 1)}` : 'OI —'}</span></span></span>
              <Spark path={paths.get(c.symbol)} card={c} up={up} />
              <span className="zb-lv"><span className="z"><b>Zone</b>{groupIN(c.zone.lo)}–{groupIN(c.zone.hi)}</span><span><b>{up ? 'Next resistance' : 'Next support'}</b>{c.zone.next_level ? groupIN(c.zone.next_level.price) : '—'}</span><span><b>VWAP</b>{groupIN(c.vwap)}</span></span>
            </button>
          );
        })}
      </div>
    </section>
  );
}

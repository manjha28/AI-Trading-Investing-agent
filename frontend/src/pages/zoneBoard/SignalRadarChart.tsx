import { useEffect, useRef } from 'react';
import type { Signals } from './types';
import { cssVar, groupIN, num, reducedMotion } from './types';
import { useFrameLoop, useThemeTick } from './motion';

/* The eight-signal radar with a sweeping beam, the -10..+10 signal score as a gauge, the six score parts with their reasons,
 * and the expected range by expiry. Every value comes from /zone-board/stocks/{symbol}/signals; a spoke with no data shows a dash
 * and sits at the centre, never at a made-up value. */

const SCORE_PARTS = ['oi', 'options', 'vwap', 'profile', 'rsi', 'price_action'];
const sg = (x: number | null | undefined, places = 1) => (x === null || x === undefined ? '—' : `${x > 0 ? '+' : x < 0 ? '−' : ''}${Math.abs(x).toFixed(places)}`);
const word = (score: number | null) => (score === null ? 'unknown' : score >= 2.5 ? 'bullish' : score <= -2.5 ? 'bearish' : 'neutral');

/** Digits that roll into place, like an odometer. The text itself is the accessible value. */
export function Odometer({ text }: { text: string }) {
  const ref = useRef<HTMLSpanElement | null>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el) return undefined;
    const id = window.requestAnimationFrame(() => window.requestAnimationFrame(() => {
      el.querySelectorAll<HTMLElement>('.zb-odc').forEach((c) => { c.style.transform = `translateY(-${Number(c.dataset.d) * 10}%)`; });
    }));
    return () => window.cancelAnimationFrame(id);
  }, [text]);
  return (
    <span ref={ref} className="zb-odo" aria-label={text}>
      {[...text].map((ch, i) => (/\d/.test(ch)
        ? <span key={`${i}-${text}`} className="zb-od" aria-hidden="true"><span className="zb-odc" data-d={ch}>{'0123456789'.split('').map((d) => <i key={d}>{d}</i>)}</span></span>
        : <span key={`${i}-${text}`} aria-hidden="true">{ch}</span>))}
    </span>
  );
}

function Radar({ signals }: { signals: Signals }) {
  const ref = useRef<HTMLCanvasElement | null>(null);
  const st = useRef({ cur: Array(8).fill(50) as number[], from: Array(8).fill(50) as number[], to: Array(8).fill(50) as number[], t0: 0, ang: -Math.PI / 2, ping: Array(8).fill(0) as number[], prev: 0 });
  const sig = useRef(signals);
  sig.current = signals;
  const theme = useThemeTick();
  const colRef = useRef<Record<'ink' | 'mute' | 'line' | 'beam' | 'up' | 'dn' | 'card', string> | null>(null);
  useEffect(() => {
    const v = (n: string, f: string) => cssVar(n, ref.current) || f;
    colRef.current = { ink: v('--text', 'rgb(230,234,238)'), mute: v('--text-muted', 'rgb(160,173,186)'), line: v('--border', 'rgb(35,42,50)'), beam: v('--link', 'rgb(106,169,255)'),
      up: v('--positive', 'rgb(25,211,138)'), dn: v('--negative', 'rgb(255,81,96)'), card: v('--surface-1', 'rgb(18,23,29)') };
  }, [theme]);
  const draw = (t: number) => {
    const cv = ref.current, s = st.current, data = sig.current, col0 = colRef.current;
    if (!cv || !col0) return;
    const w = cv.clientWidth;
    if (!w) return;
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    if (cv.width !== Math.round(w * dpr)) { cv.width = Math.round(w * dpr); cv.height = Math.round(w * dpr); }
    const x = cv.getContext('2d');
    if (!x) return;
    const rm = reducedMotion(), dt = s.prev ? Math.min(0.05, (t - s.prev) / 1000) : 0;
    s.prev = t;
    x.setTransform(dpr, 0, 0, dpr, 0, 0); x.clearRect(0, 0, w, w);
    const { ink, mute, line, beam, up, dn, card } = col0;
    const c = w / 2, R = c - 62;
    const k = rm ? 1 : 1 - Math.pow(1 - Math.min(1, (t - s.t0) / 900), 3);
    s.cur = s.from.map((f, i) => f + (s.to[i] - f) * k);
    const A = (i: number) => (i * Math.PI) / 4 - Math.PI / 2, P = (i: number, val: number): [number, number] => [c + Math.cos(A(i)) * R * val / 100, c + Math.sin(A(i)) * R * val / 100];
    x.lineWidth = 1;
    for (const r of [25, 50, 75, 100]) {
      x.strokeStyle = r === 50 ? mute : line; x.setLineDash(r === 50 ? [4, 4] : []); x.beginPath();
      for (let i = 0; i <= 8; i += 1) { const [a, b] = P(i % 8, r); if (i) x.lineTo(a, b); else x.moveTo(a, b); }
      x.stroke();
    }
    x.setLineDash([]);
    for (let i = 0; i < 8; i += 1) { x.strokeStyle = line; x.beginPath(); x.moveTo(c, c); const [a, b] = P(i, 100); x.lineTo(a, b); x.stroke(); }
    if (!rm) s.ang += dt * 1.6;
    const ang = s.ang;
    if (!rm) {
      for (let j = 0; j < 28; j += 1) { const a0 = ang - j * 0.045, a1 = a0 - 0.05; x.fillStyle = beam; x.globalAlpha = 0.32 * (1 - j / 28) ** 1.6; x.beginPath(); x.moveTo(c, c); x.arc(c, c, R, a1, a0); x.closePath(); x.fill(); }
      x.globalAlpha = 0.9; x.strokeStyle = beam; x.lineWidth = 2; x.beginPath(); x.moveTo(c, c); x.lineTo(c + Math.cos(ang) * R, c + Math.sin(ang) * R); x.stroke(); x.globalAlpha = 1;
    }
    const col = (data.score ?? 0) < 0 ? dn : up;
    x.fillStyle = col; x.globalAlpha = 0.22; x.beginPath();
    s.cur.forEach((val, i) => { const [a, b] = P(i, val); if (i) x.lineTo(a, b); else x.moveTo(a, b); });
    x.closePath(); x.fill(); x.globalAlpha = 1; x.strokeStyle = col; x.lineWidth = 2; x.stroke();
    const na = (((ang + Math.PI / 2) % (2 * Math.PI)) + 2 * Math.PI) % (2 * Math.PI);
    s.cur.forEach((val, i) => {
      const dd = na - (i * Math.PI) / 4;
      if (!rm && dd >= 0 && dd < dt * 1.6 + 0.001) s.ping[i] = 1;
      const [a, b] = P(i, val);
      if (s.ping[i] > 0) { x.strokeStyle = col; x.globalAlpha = s.ping[i]; x.lineWidth = 1.5; x.beginPath(); x.arc(a, b, 4 + (1 - s.ping[i]) * 14, 0, 6.283); x.stroke(); s.ping[i] = Math.max(0, s.ping[i] - dt * 1.4); }
      x.globalAlpha = 1; x.fillStyle = data.spokes[i]?.value === null ? line : col; x.beginPath(); x.arc(a, b, 4, 0, 6.283); x.fill(); x.strokeStyle = card; x.lineWidth = 1.5; x.stroke();
    });
    data.spokes.forEach((sp, i) => {
      const [a, b] = P(i, 100), ca = Math.cos(A(i)), sa = Math.sin(A(i));
      x.textAlign = ca > 0.3 ? 'left' : ca < -0.3 ? 'right' : 'center';
      const lx = a + ca * 10, ly = b + sa * 12 + (sa > 0.3 ? 8 : sa < -0.3 ? -4 : 4), words = sp.label.split(' '), two = sp.label.length > 12 && words.length > 1;
      x.fillStyle = ink; x.font = '600 12px DM Sans, sans-serif';
      if (two) { x.fillText(words.slice(0, Math.ceil(words.length / 2)).join(' '), lx, ly - 7); x.fillText(words.slice(Math.ceil(words.length / 2)).join(' '), lx, ly + 7); } else x.fillText(sp.label, lx, ly);
      x.fillStyle = mute; x.font = '11px IBM Plex Mono, monospace'; x.fillText(sp.value === null ? '—' : String(sp.value), lx, ly + (two ? 21 : 14));
    });
  };
  const drawRef = useRef(draw);
  drawRef.current = draw;
  useFrameLoop(ref, draw);
  // a new stock moves the shape from where it was; with reduced motion it jumps there and is drawn once
  useEffect(() => {
    const s = st.current;
    s.from = s.cur.slice(); s.to = signals.spokes.map((x) => (x.value === null ? 0 : Math.min(100, Math.max(0, x.value)))); s.t0 = performance.now();
    if (reducedMotion()) drawRef.current(performance.now());
  }, [signals, theme]);
  const text = signals.spokes.map((s) => `${s.label} ${s.value ?? 'unknown'}`).join(', ');
  return <canvas ref={ref} className="zb-radar" role="img" aria-label={`Eight-signal radar, 50 is neutral and above 50 leans bullish: ${text}.`} />;
}

export function SignalPanel({ signals, symbol, last }: { signals: Signals | null; symbol: string; last: string }) {
  if (!signals) return <section className="zb-sig" aria-label="Signals"><p className="zb-empty">Reading the signals…</p></section>;
  const known = signals.spokes.filter((s) => s.value !== null);
  const score = signals.score;
  const parts = signals.spokes.filter((s) => SCORE_PARTS.includes(s.key));
  const agree = parts.filter((s) => s.component !== null && s.component !== 0 && score !== null && (s.component > 0) === (score > 0)).length;
  const nKnown = parts.filter((s) => s.component !== null).length;
  const r = signals.range;
  const lo = r ? Math.min(num(r.lo), num(last)) - num(r.daily_atr) : 0, hi = r ? Math.max(num(r.hi), num(last)) + num(r.daily_atr) : 1;
  const X = (v: number) => ((v - lo) / (hi - lo || 1)) * 100;
  const w = word(score);
  return (
    <section className="zb-sig" aria-label={`${symbol} signals`}>
      <p className="zb-lead">
        {symbol} reads {w} (<b><Odometer text={sg(score)} /></b> of 10){nKnown ? `, with ${agree} of ${nKnown} score signals agreeing` : ''}.
        {r && <> Expected <b><Odometer text={groupIN(r.lo)} /></b> to <b><Odometer text={groupIN(r.hi)} /></b> {r.to ? 'by expiry' : `over the next ${r.sessions} sessions`}</>}
        {signals.conviction !== null && <>, <b><Odometer text={String(signals.conviction)} />%</b> conviction</>}.
      </p>
      <div className="zb-sig-grid">
        <div className="zb-sig-card">
          <h4>Eight signals <small>{known.length} of 8 with data</small></h4>
          <Radar signals={signals} />
          <ul className="zb-axes">{signals.spokes.map((s) => <li key={s.key}><span>{s.label}</span><b>{s.value ?? '—'}</b><small>{s.reason}</small></li>)}</ul>
        </div>
        <div className="zb-sig-card">
          <h4>Signal score <small>−10 to +10</small></h4>
          <div className="zb-gauge" aria-hidden="true">
            <svg viewBox="0 0 200 110"><path d="M10 100 A90 90 0 0 1 190 100" className="zb-gauge-track" /><path d="M10 100 A90 90 0 0 1 100 10" className="zb-gauge-dn" /><path d="M100 10 A90 90 0 0 1 190 100" className="zb-gauge-up" />
              <line x1="100" y1="100" x2="100" y2="24" className="zb-needle" style={{ transform: `rotate(${((score ?? 0) / 10) * 90}deg)` }} /><circle cx="100" cy="100" r="6" className="zb-needle-hub" /></svg>
          </div>
          <div className="zb-gval"><Odometer text={sg(score)} /> <span className={`zb-pill ${w}`}>{w.toUpperCase()}</span></div>
          <div className="zb-comps">
            {parts.map((s) => {
              const c = s.component, wd = c === null ? 0 : (Math.abs(c) / 2) * 50;
              return (
                <div key={s.key} className="zb-comp">
                  <span>{s.label}</span>
                  <span className="zb-cb"><i className={c !== null && c < 0 ? 'dn' : 'up'} style={{ left: `${c !== null && c < 0 ? 50 - wd : 50}%`, width: `${wd}%` }} /></span>
                  <b className={c === null ? '' : c > 0 ? 'pos' : c < 0 ? 'neg' : ''}>{sg(c)}</b>
                  <small>{c === null ? 'No data, left out of the score' : c > 0 ? 'Leans bullish' : c < 0 ? 'Leans bearish' : 'Neutral'}: {s.reason}.</small>
                </div>
              );
            })}
          </div>
          <h4>Expected range</h4>
          {r ? (
            <>
              <div className="zb-rng" aria-hidden="true"><i className="zb-eb" style={{ left: `${X(num(r.lo))}%`, width: `${X(num(r.hi)) - X(num(r.lo))}%` }} /><span className="zb-sp" style={{ left: `${X(num(last))}%` }}><span>{groupIN(last)}</span></span></div>
              <p className="zb-sub">{groupIN(r.lo)} to {groupIN(r.hi)} over {r.sessions} session{r.sessions === 1 ? '' : 's'}{r.to ? ' to the option expiry' : ''}: price ± daily ATR {groupIN(r.daily_atr)} × √{r.sessions}. Conviction is the share of signal strength that agrees with the score's direction.</p>
            </>
          ) : <p className="zb-sub">— No daily bars are stored for this stock, so no ATR and no range.</p>}
          <p className="zb-sub">{signals.method}</p>
        </div>
      </div>
    </section>
  );
}

import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import type { Detail, Zone } from './types';
import { groupIN, istTime, num, useSvgFont } from './types';

type Dir = 'bullish' | 'bearish';
const MIN_VISIBLE = 12;
const DEFAULT_WINDOW = 40;   // every stock opens showing this many candles, so the default zoom level never depends on how old its zone is
const W = 640, H = 540, PL = 8, PR = 68, PT = 14, PB = 26, VOL = 64;     // drawn close to its on-screen width, so 12px labels stay about 12px
const PLOT_W = W - PL - PR;

/** The selected stock's completed 5-minute candles with VWAP, its zones, swing support / resistance and the invalidation line. Drag to pan, scroll or +/- to zoom, hover for the candle's figures.
 * Positions are computed from the API's price strings; every printed figure is the string itself. */
export function ZoneChart({ detail, direction }: { detail: Detail; direction: Dir }) {
  const c = detail.candles;
  const N = c.length;
  const clip = useId().replace(/:/g, '');
  const svgRef = useRef<SVGSVGElement | null>(null);
  const drag = useRef<{ x: number; from: number } | null>(null);
  const touches = useRef<Map<number, number>>(new Map());   // active touch pointers: pointerId -> last clientX, for the one-finger-scrolls/two-finger-pans split
  const pinch = useRef<{ dist: number; n: number } | null>(null);
  const [view, setView] = useState({ from: 0, n: N });
  const [hover, setHover] = useState<number | null>(null);
  const font = useSvgFont(W);
  const setSvg = useCallback((el: SVGSVGElement | null) => { svgRef.current = el; return font.ref(el); }, [font.ref]);

  // Open on the order block, not the whole session: a fixed-size window starting 10 candles before it, so every
  // stock opens at the same default zoom level regardless of how old its zone is (a wide session never leaks in).
  useEffect(() => {
    const zi = detail.live_zones[direction]?.zone_index ?? -1;
    const n0 = Math.min(N, DEFAULT_WINDOW);
    const from0 = zi >= 0 ? Math.max(0, Math.min(zi - 10, N - n0)) : Math.max(0, N - n0);
    setView({ from: from0, n: n0 });
    setHover(null);
  }, [detail.symbol, direction, N]); // eslint-disable-line react-hooks/exhaustive-deps

  const fit = useCallback((from: number, n: number) => {
    const nn = Math.max(Math.min(MIN_VISIBLE, N), Math.min(N, Math.round(n)));
    return { n: nn, from: Math.max(0, Math.min(N - nn, Math.round(from))) };
  }, [N]);
  const zoomAt = useCallback((factor: number, anchor: number) => {
    setView((v) => {
      const frac = (anchor - v.from) / v.n;
      const n = Math.max(Math.min(MIN_VISIBLE, N), Math.min(N, Math.round(v.n * factor)));
      return fit(anchor - frac * n, n);
    });
  }, [N, fit]);

  const { from, n } = view;
  const to = from + n;
  const step = PLOT_W / n;
  const X = (i: number) => PL + (i - from + 0.5) * step;
  const bw = step * 0.62;
  const right = W - PR;
  const priceBottom = H - PB - VOL - 6;
  const volTop = priceBottom + 8;
  const bull = direction === 'bullish';
  const tone = bull ? 'var(--positive)' : 'var(--negative)';
  const primary: Zone | undefined = detail.live_zones[direction];

  const g = useMemo(() => {
    const o = c.map((x) => num(x.o)), h = c.map((x) => num(x.h)), l = c.map((x) => num(x.l)), cl = c.map((x) => num(x.c)), v = c.map((x) => x.v);
    return { o, h, l, cl, v };
  }, [c]);
  const range = useMemo(() => {
    let lo = Infinity, hi = -Infinity, vmax = 1;
    for (let i = from; i < to; i += 1) { lo = Math.min(lo, g.l[i]); hi = Math.max(hi, g.h[i]); vmax = Math.max(vmax, g.v[i]); }
    if (primary) { lo = Math.min(lo, num(primary.lo)); hi = Math.max(hi, num(primary.hi)); }
    const pad = (hi - lo) * 0.07 || 1;
    return { lo: lo - pad, hi: hi + pad, vmax };
  }, [g, from, to, primary]);
  const Y = (p: number) => PT + ((range.hi - p) / (range.hi - range.lo)) * (priceBottom - PT);
  const yLast = Y(num(detail.last));

  const idxAt = (clientX: number) => {
    const r = svgRef.current?.getBoundingClientRect();
    if (!r || r.width === 0) return null;
    const x = ((clientX - r.left) / r.width) * W;
    if (x < PL || x > right) return null;
    return Math.max(from, Math.min(to - 1, from + Math.floor((x - PL) / step)));
  };

  useEffect(() => {
    const el = svgRef.current;
    if (!el) return undefined;
    const onWheel = (e: WheelEvent) => {
      if (!e.ctrlKey && !e.metaKey) return;   // B4: plain wheel scrolls the page; only Ctrl/Cmd+wheel zooms the chart
      const i = idxAt(e.clientX);
      if (i === null) return;
      e.preventDefault();
      zoomAt(e.deltaY > 0 ? 1.18 : 1 / 1.18, i);
    };
    el.addEventListener('wheel', onWheel, { passive: false });
    return () => el.removeEventListener('wheel', onWheel);
  });

  // B4: a mouse click-drag always pans. A touch drag only pans/pinch-zooms with TWO fingers down; one finger
  // is left alone entirely (no capture, no preventDefault) so the page scrolls normally, same as everywhere else.
  const down = (e: React.PointerEvent<SVGSVGElement>) => {
    if (e.pointerType === 'touch') {
      touches.current.set(e.pointerId, e.clientX);
      if (touches.current.size !== 2) return;
      const xs = Array.from(touches.current.values());
      pinch.current = { dist: Math.max(1, Math.abs(xs[0] - xs[1])), n };
      drag.current = { x: (xs[0] + xs[1]) / 2, from };
      e.currentTarget.setPointerCapture(e.pointerId);
      return;
    }
    drag.current = { x: e.clientX, from };
    e.currentTarget.setPointerCapture(e.pointerId);
  };
  const move = (e: React.PointerEvent<SVGSVGElement>) => {
    if (e.pointerType === 'touch') {
      if (!touches.current.has(e.pointerId)) return;   // a one-finger touch we deliberately never captured
      touches.current.set(e.pointerId, e.clientX);
      if (touches.current.size !== 2 || !drag.current || !pinch.current) return;
      const r = e.currentTarget.getBoundingClientRect();
      if (!r.width) return;
      const xs = Array.from(touches.current.values());
      const midX = (xs[0] + xs[1]) / 2;
      const dist = Math.max(1, Math.abs(xs[0] - xs[1]));
      const newN = pinch.current.n * (pinch.current.dist / dist);   // fingers spreading apart: dist grows, n shrinks -> zoom in
      const candles = ((midX - drag.current.x) / r.width) * W / step;
      setView(fit(drag.current.from - candles, newN));
      return;
    }
    const r = e.currentTarget.getBoundingClientRect();
    if (drag.current && r.width) {
      const candles = ((e.clientX - drag.current.x) / r.width) * W / step;
      setView((v) => fit(drag.current ? drag.current.from - candles : v.from, v.n));
    }
    setHover(idxAt(e.clientX));
  };
  const up = (e: React.PointerEvent<SVGSVGElement>) => {
    if (e.pointerType === 'touch') {
      touches.current.delete(e.pointerId);
      if (touches.current.size < 2) { drag.current = null; pinch.current = null; }
      if (e.currentTarget.hasPointerCapture(e.pointerId)) e.currentTarget.releasePointerCapture(e.pointerId);
      return;
    }
    drag.current = null;
    if (e.currentTarget.hasPointerCapture(e.pointerId)) e.currentTarget.releasePointerCapture(e.pointerId);
  };
  const key = (e: React.KeyboardEvent) => {
    const mid = from + Math.floor(n / 2);
    if (e.key === 'ArrowLeft') setView((v) => fit(v.from - Math.max(1, Math.round(v.n / 8)), v.n));
    else if (e.key === 'ArrowRight') setView((v) => fit(v.from + Math.max(1, Math.round(v.n / 8)), v.n));
    else if (e.key === '+' || e.key === '=') zoomAt(1 / 1.3, mid);
    else if (e.key === '-') zoomAt(1.3, mid);
    else if (e.key === '0') setView({ from: 0, n: N });
    else return;
    e.preventDefault();
  };

  const hours = c.map((x, i) => (istTime(x.t).endsWith(':00') || istTime(x.t).endsWith(':30') ? i : -1)).filter((i) => i >= from && i < to);
  const others = detail.zones.filter((z) => z.direction === direction && (!primary || z.zone_time !== primary.zone_time));
  const vwapPts = detail.vwap.map((v, i) => (v === null || i < from - 1 || i > to ? null : `${X(i).toFixed(1)},${Y(num(v)).toFixed(1)}`)).filter(Boolean).join(' ');
  const levels = [...detail.levels.resistance.map((x, i) => ({ ...x, tag: `R${i + 1}` })), ...detail.levels.support.map((x, i) => ({ ...x, tag: `S${i + 1}` }))];
  // B1: OB / invalidation / R-S / VWAP labels live in the right margin as stacked chips, never on the candles -
  // collect each at its natural price height, then push any that are too close to the previous one further down.
  const CHIP_H = 16, CHIP_GAP = 17;
  const marginChips: { key: string; label: string; y: number; color: string }[] = [];
  if (primary) {
    marginChips.push({ key: 'ob', label: `OB ${groupIN(bull ? primary.hi : primary.lo)}`, y: Y(num(bull ? primary.hi : primary.lo)), color: 'var(--text)' });
    marginChips.push({ key: 'inv', label: `Inv ${groupIN(primary.invalidation)}`, y: Y(num(primary.invalidation)), color: 'var(--text-muted)' });
  }
  levels.forEach((v) => marginChips.push({ key: v.tag, label: `${v.tag} ${groupIN(v.price)}`, y: Y(num(v.price)), color: 'var(--caution)' }));
  const lastVwap = [...detail.vwap].reverse().find((v) => v !== null && v !== undefined) ?? null;
  if (lastVwap) marginChips.push({ key: 'vwap', label: `VWAP ${groupIN(lastVwap)}`, y: Y(num(lastVwap)), color: 'var(--link)' });
  const yLastTag = Y(num(detail.last));   // the "last price" tag's own slot - chips must stack around it too, not just each other
  marginChips.push({ key: '__last', label: '', y: yLastTag, color: '' });
  marginChips.sort((a, b) => a.y - b.y);
  for (let i = 1; i < marginChips.length; i += 1) {
    if (marginChips[i].y - marginChips[i - 1].y < CHIP_GAP) marginChips[i].y = marginChips[i - 1].y + CHIP_GAP;
  }
  for (const chip of marginChips) chip.y = Math.max(PT + CHIP_H / 2 + 2, Math.min(priceBottom - 4, chip.y));
  const lastChipIndex = marginChips.findIndex((c) => c.key === '__last');
  if (lastChipIndex >= 0) marginChips.splice(lastChipIndex, 1);   // only used to reserve a slot; the real price tag renders separately
  const zx = (z: Zone) => X(Math.max(0, z.zone_index)) - bw / 2;
  const zEnd = (z: Zone) => (z.status === 'mitigated' && z.touch_index !== null ? X(z.touch_index) : right);
  const hv = hover !== null ? hover : null;
  const hx = hv !== null ? X(hv) : 0;
  const hVwap = hv !== null && detail.vwap[hv] ? detail.vwap[hv] : null;
  const hNote = hv === null ? null : primary && hv === primary.zone_index ? 'Order-block candle' : primary && hv === primary.impulse_index ? 'Impulse candle' : null;
  const lines = hv === null ? [] : [
    `${istTime(c[hv].t)} IST${hNote ? ` · ${hNote}` : ''}`,
    `O ${groupIN(c[hv].o)}   H ${groupIN(c[hv].h)}`, `L ${groupIN(c[hv].l)}   C ${groupIN(c[hv].c)}`,
    `Vol ${c[hv].v.toLocaleString('en-IN')}`, `VWAP ${hVwap ? groupIN(hVwap) : '—'}`,
    ...(primary && hv === primary.impulse_index ? [`Range ${primary.range_x_atr ?? '—'}× ATR · vol ${primary.volume_x ?? '—'}×`, `Closed past ${primary.break_level ? groupIN(primary.break_level) : '—'}`] : []),
  ];
  const tipW = 214, tipH = 17 * lines.length + 12;
  const tipX = hx + 14 + tipW > right ? hx - 14 - tipW : hx + 14;
  const zoomed = n < N;

  return (
    <div className="zb-chartbox">
      <div className="zb-chartbar" role="group" aria-label="Chart controls">
        <span>Click-drag to pan (two fingers on touch) · Ctrl/Cmd+scroll, pinch or +/− to zoom · hover for details</span>
        <button type="button" onClick={() => setView((v) => fit(v.from - Math.max(1, Math.round(v.n / 4)), v.n))} aria-label="Pan earlier" disabled={from === 0}>‹</button>
        <button type="button" onClick={() => setView((v) => fit(v.from + Math.max(1, Math.round(v.n / 4)), v.n))} aria-label="Pan later" disabled={to >= N}>›</button>
        <button type="button" onClick={() => zoomAt(1 / 1.4, from + Math.floor(n / 2))} aria-label="Zoom in" disabled={n <= Math.min(MIN_VISIBLE, N)}>+</button>
        <button type="button" onClick={() => zoomAt(1.4, from + Math.floor(n / 2))} aria-label="Zoom out" disabled={!zoomed}>−</button>
        <button type="button" onClick={() => setView({ from: 0, n: N })} disabled={!zoomed}>Reset</button>
      </div>
      <svg ref={setSvg} style={font.style} className="zb-chart interactive" viewBox={`0 0 ${W} ${H}`} role="img" tabIndex={0} onKeyDown={key}
        aria-label={`${detail.symbol} completed 5-minute candles with VWAP and ${direction} zones. Arrow keys pan, plus and minus zoom, zero resets.`}
        onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={up} onPointerLeave={() => { if (!drag.current) setHover(null); }}>
        <defs><clipPath id={clip}><rect x={PL} y={PT - 4} width={PLOT_W} height={H - PT - PB + 4} /></clipPath></defs>
        {[0, 1, 2, 3, 4].map((k) => { const p = range.lo + ((range.hi - range.lo) * k) / 4; return <g key={k}><line x1={PL} x2={right} y1={Y(p)} y2={Y(p)} stroke="var(--border)" /><text x={right + 6} y={Y(p) + 3}>{p.toFixed(2)}</text></g>; })}
        {hours.map((i) => <g key={`t${i}`}><line x1={X(i)} x2={X(i)} y1={PT} y2={H - PB} stroke="var(--border)" strokeDasharray="1 5" /><text x={X(i)} y={H - 8} textAnchor="middle">{istTime(c[i].t)}</text></g>)}
        <g clipPath={`url(#${clip})`}>
          {others.map((z, i) => (
            <rect key={`z${i}`} x={zx(z)} y={Y(num(z.hi))} width={Math.max(2, zEnd(z) - zx(z))} height={Math.max(2, Y(num(z.lo)) - Y(num(z.hi)))}
              fill={tone} fillOpacity={z.status === 'mitigated' ? 0.06 : 0.12} stroke={tone} strokeOpacity={0.5} strokeDasharray={z.status === 'mitigated' ? '3 3' : undefined} />
          ))}
          {primary && (
            <>
              <rect x={zx(primary)} y={Y(num(primary.hi))} width={Math.max(2, right - zx(primary))} height={Math.max(3, Y(num(primary.lo)) - Y(num(primary.hi)))} fill={tone} fillOpacity={0.18} stroke={tone} strokeWidth={1.4} />
              <line x1={zx(primary)} x2={right} y1={Y(num(primary.invalidation))} y2={Y(num(primary.invalidation))} stroke="var(--text-muted)" strokeWidth={1.4} strokeDasharray="6 4" />
            </>
          )}
          {levels.map((v) => (
            <line key={v.tag} x1={PL} x2={right} y1={Y(num(v.price))} y2={Y(num(v.price))} stroke="var(--caution)" strokeDasharray="1 4" strokeWidth={1.3} />
          ))}
          {vwapPts && <polyline fill="none" stroke="var(--link)" strokeWidth={1.4} strokeDasharray="5 3" points={vwapPts} />}
          {c.map((x, i) => {
            if (i < from - 1 || i > to) return null;
            const up = g.cl[i] >= g.o[i];
            const col = up ? 'var(--positive)' : 'var(--negative)';
            return (
              <g key={x.t} opacity={hv !== null && hv !== i ? 0.85 : 1}>
                <line x1={X(i)} x2={X(i)} y1={Y(g.h[i])} y2={Y(g.l[i])} stroke={col} />
                <rect x={X(i) - bw / 2} y={Y(Math.max(g.o[i], g.cl[i]))} width={bw} height={Math.max(1, Math.abs(Y(g.o[i]) - Y(g.cl[i])))} fill={up ? 'none' : col} stroke={col} strokeWidth={1.2} />
                <rect x={X(i) - bw / 2} y={volTop + (1 - g.v[i] / range.vmax) * VOL} width={bw} height={Math.max(1, (g.v[i] / range.vmax) * VOL)} fill={col} opacity={0.55} />
              </g>
            );
          })}
          {primary && primary.zone_index >= 0 && (
            <rect x={X(primary.zone_index) - bw - 2} y={Y(g.h[primary.zone_index]) - 3} width={bw * 2 + 4} height={Y(g.l[primary.zone_index]) - Y(g.h[primary.zone_index]) + 6} fill="none" stroke="var(--text)" strokeWidth={1.2} />
          )}
          {primary && primary.impulse_index >= 0 && (() => {
            const impulseLabel = `impulse${primary.range_x_atr !== null ? ` ${primary.range_x_atr}×ATR` : ''}`;
            const rawY = bull ? Y(g.h[primary.impulse_index]) - 6 : Y(g.l[primary.impulse_index]) + 16;
            const labelY = Math.max(PT + 11, Math.min(priceBottom - 4, rawY));   // clamped: never floats outside the plot area
            const labelW = impulseLabel.length * 6 + 8;
            return (
              <>
                <rect x={X(primary.impulse_index) - step / 2} y={PT} width={step} height={priceBottom - PT} fill={tone} fillOpacity={0.1} />
                {primary.break_level && <line x1={X(Math.max(0, primary.impulse_index - 5)) - step / 2} x2={X(primary.impulse_index) + step / 2} y1={Y(num(primary.break_level))} y2={Y(num(primary.break_level))} stroke={tone} strokeWidth={1.2} strokeDasharray="2 2" />}
                {primary.zone_index >= 0 && <line x1={X(primary.zone_index)} x2={X(primary.impulse_index)} y1={bull ? Y(g.l[primary.zone_index]) + 8 : Y(g.h[primary.zone_index]) - 8} y2={bull ? Y(g.l[primary.zone_index]) + 8 : Y(g.h[primary.zone_index]) - 8} stroke="var(--text-muted)" strokeWidth={1} />}
                <rect x={X(primary.impulse_index) - labelW / 2} y={labelY - 11} width={labelW} height={14} rx={3} fill="var(--surface-1)" stroke="var(--border-strong)" />
                <text x={X(primary.impulse_index)} y={labelY} textAnchor="middle" fill="var(--text)">{impulseLabel}</text>
              </>
            );
          })()}
          {to >= N && (
            <>
              <circle cx={X(N - 1)} cy={yLast} r={7} fill="none" stroke={tone} strokeWidth={2} />
              <circle cx={X(N - 1)} cy={yLast} r={3} fill={tone} />
            </>
          )}
        </g>
        <text x={PL + 2} y={volTop + 9} opacity={0.8}>volume</text>
        {marginChips.map((chip) => (
          <g key={chip.key}>
            <rect x={right + 2} y={chip.y - 8} width={PR - 4} height={14} rx={3} fill="var(--surface-1)" stroke="var(--border-strong)" />
            <text x={right + 6} y={chip.y + 2} fill={chip.color}>{chip.label}</text>
          </g>
        ))}
        <line x1={PL} x2={right} y1={yLast} y2={yLast} stroke="var(--text)" strokeWidth={0.7} strokeDasharray="2 3" />
        <rect x={right + 2} y={yLast - 9} width={PR - 4} height={18} rx={3} fill="var(--text)" />
        <text x={right + (PR - 4) / 2 + 2} y={yLast + 4} textAnchor="middle" fill="var(--bg)">{groupIN(detail.last)}</text>
        {hv !== null && (
          <g pointerEvents="none">
            <line x1={hx} x2={hx} y1={PT} y2={H - PB} stroke="var(--text-muted)" strokeWidth={0.8} />
            <line x1={PL} x2={right} y1={Y(g.cl[hv])} y2={Y(g.cl[hv])} stroke="var(--text-muted)" strokeWidth={0.6} strokeDasharray="2 3" />
            <rect x={right + 2} y={Y(g.cl[hv]) - 9} width={PR - 4} height={18} rx={3} fill="var(--info)" />
            <text x={right + (PR - 4) / 2 + 2} y={Y(g.cl[hv]) + 4} textAnchor="middle" fill="var(--bg)">{groupIN(c[hv].c)}</text>
            <rect x={tipX} y={PT + 6} width={tipW} height={tipH} rx={5} fill="var(--surface-1)" stroke="var(--border-strong)" />
            {lines.map((t, i) => <text key={i} x={tipX + 8} y={PT + 23 + i * 17} fill={i === 0 ? 'var(--text)' : 'var(--text-muted)'} fontWeight={i === 0 ? 600 : 400}>{t}</text>)}
          </g>
        )}
      </svg>
    </div>
  );
}

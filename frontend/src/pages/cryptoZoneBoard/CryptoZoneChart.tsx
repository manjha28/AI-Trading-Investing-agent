import { useCallback, useId, useMemo, useRef, useState } from 'react';
import type { Detail, Zone } from './types';
import { groupIN, num, utcTime } from './types';

type Dir = 'bullish' | 'bearish';
const MIN_VISIBLE = 12;
const W = 640, H = 420, PL = 8, PR = 72, PT = 14, PB = 22, VOL = 50;
const PLOT_W = W - PL - PR;

/** Same visual language as the equity ZoneChart.tsx (candles, zone rectangle, right-margin label chips so
 * nothing overlaps candles, VWAP, support/resistance) but for a rolling 24/7 window - no session hours,
 * no "day open" anchor. A separate component, not a shared one: the equity chart is session-aware in ways
 * that don't translate, and this must never risk changing equity behaviour. */
export function CryptoZoneChart({ detail, direction }: { detail: Detail; direction: Dir }) {
  const c = detail.candles ?? [];
  const N = c.length;
  const clip = useId().replace(/:/g, '');
  const svgRef = useRef<SVGSVGElement | null>(null);
  const drag = useRef<{ x: number; from: number } | null>(null);
  const [view, setView] = useState({ from: Math.max(0, N - 60), n: Math.min(60, N) });
  const [hover, setHover] = useState<number | null>(null);
  const primary: Zone | undefined = detail.zones?.[direction];
  const bull = direction === 'bullish';
  const tone = bull ? 'var(--positive)' : 'var(--negative)';

  const { from, n } = view;
  const to = Math.min(N, from + n);
  const step = PLOT_W / Math.max(1, n);
  const X = useCallback((i: number) => PL + (i - from + 0.5) * step, [from, step]);
  const bw = step * 0.62;
  const right = W - PR;
  const priceBottom = H - PB - VOL - 6;
  const volTop = priceBottom + 8;

  const g = useMemo(() => ({
    o: c.map((x) => num(x.o)), h: c.map((x) => num(x.h)), l: c.map((x) => num(x.l)), cl: c.map((x) => num(x.c)), v: c.map((x) => x.v),
  }), [c]);
  const range = useMemo(() => {
    let lo = Infinity, hi = -Infinity, vmax = 1;
    for (let i = from; i < to; i += 1) { lo = Math.min(lo, g.l[i]); hi = Math.max(hi, g.h[i]); vmax = Math.max(vmax, g.v[i]); }
    if (primary) { lo = Math.min(lo, num(primary.lo)); hi = Math.max(hi, num(primary.hi)); }
    const pad = (hi - lo) * 0.07 || 1;
    return { lo: lo - pad, hi: hi + pad, vmax };
  }, [g, from, to, primary]);
  const Y = useCallback((p: number) => PT + ((range.hi - p) / (range.hi - range.lo)) * (priceBottom - PT), [range, priceBottom]);

  const fit = useCallback((f: number, nn0: number) => {
    const nn = Math.max(Math.min(MIN_VISIBLE, N), Math.min(N, Math.round(nn0)));
    return { n: nn, from: Math.max(0, Math.min(N - nn, Math.round(f))) };
  }, [N]);
  const zoomAt = useCallback((factor: number, anchor: number) => {
    setView((v) => { const frac = (anchor - v.from) / v.n; const nn = v.n * factor; return fit(anchor - frac * nn, nn); });
  }, [fit]);

  const levels = detail.levels ? [...detail.levels.resistance.map((x, i) => ({ ...x, tag: `R${i + 1}` })), ...detail.levels.support.map((x, i) => ({ ...x, tag: `S${i + 1}` }))] : [];
  const vwapSeries = detail.vwap_series ?? [];
  const vwapPts = vwapSeries.map((v, i) => (v === null || i < from - 1 || i > to ? null : `${X(i).toFixed(1)},${Y(num(v)).toFixed(1)}`)).filter(Boolean).join(' ');
  const lastVwap = [...vwapSeries].reverse().find((v) => v !== null) ?? null;
  const zx = (idx: number) => X(Math.max(0, idx)) - bw / 2;

  // B1-style margin chips: OB / invalidation / R-S / VWAP, stacked with a minimum gap so nothing collides.
  const CHIP_H = 16, CHIP_GAP = 17;
  const chips: { key: string; label: string; y: number; color: string }[] = [];
  if (primary) {
    chips.push({ key: 'ob', label: `OB ${groupIN(bull ? primary.hi : primary.lo)}`, y: Y(num(bull ? primary.hi : primary.lo)), color: 'var(--text)' });
    chips.push({ key: 'inv', label: `Inv ${groupIN(primary.invalidation)}`, y: Y(num(primary.invalidation)), color: 'var(--text-muted)' });
  }
  levels.forEach((v) => chips.push({ key: v.tag, label: `${v.tag} ${groupIN(v.price)}`, y: Y(num(v.price)), color: 'var(--caution)' }));
  if (lastVwap) chips.push({ key: 'vwap', label: `VWAP ${groupIN(lastVwap)}`, y: Y(num(lastVwap)), color: 'var(--link)' });
  const yLast = Y(num(detail.last));
  chips.push({ key: '__last', label: '', y: yLast, color: '' });
  chips.sort((a, b) => a.y - b.y);
  for (let i = 1; i < chips.length; i += 1) if (chips[i].y - chips[i - 1].y < CHIP_GAP) chips[i].y = chips[i - 1].y + CHIP_GAP;
  for (const chip of chips) chip.y = Math.max(PT + CHIP_H / 2 + 2, Math.min(priceBottom - 4, chip.y));
  const marginChips = chips.filter((c2) => c2.key !== '__last');

  const hv = hover;
  const hNote = hv === null ? null : primary && hv === primary.zone_index ? 'Order-block candle' : primary && hv === primary.impulse_index ? 'Impulse candle' : null;

  return (
    <div className="zb-chartbox">
      <div className="zb-chartbar" role="group" aria-label="Chart controls">
        <span>Drag to pan · scroll to zoom · hover for details (times are UTC - crypto has no single exchange timezone)</span>
        <button type="button" onClick={() => setView((v) => fit(v.from - Math.max(1, Math.round(v.n / 4)), v.n))} disabled={from === 0}>‹</button>
        <button type="button" onClick={() => setView((v) => fit(v.from + Math.max(1, Math.round(v.n / 4)), v.n))} disabled={to >= N}>›</button>
        <button type="button" onClick={() => zoomAt(1 / 1.4, from + Math.floor(n / 2))} disabled={n <= Math.min(MIN_VISIBLE, N)}>+</button>
        <button type="button" onClick={() => zoomAt(1.4, from + Math.floor(n / 2))} disabled={n >= N}>−</button>
        <button type="button" onClick={() => setView({ from: 0, n: N })} disabled={n >= N}>Reset</button>
      </div>
      <svg ref={svgRef} className="zb-chart interactive" viewBox={`0 0 ${W} ${H}`} role="img" tabIndex={0}
        aria-label={`${detail.symbol} completed 5-minute candles with VWAP and ${direction} zones, UTC.`}
        onPointerDown={(e) => { drag.current = { x: e.clientX, from }; e.currentTarget.setPointerCapture(e.pointerId); }}
        onPointerMove={(e) => {
          const r = e.currentTarget.getBoundingClientRect();
          if (drag.current && r.width) { const cnd = ((e.clientX - drag.current.x) / r.width) * W / step; setView((v) => fit(drag.current ? drag.current.from - cnd : v.from, v.n)); }
          const x = ((e.clientX - r.left) / (r.width || 1)) * W;
          setHover(x < PL || x > right ? null : Math.max(from, Math.min(to - 1, from + Math.floor((x - PL) / step))));
        }}
        onPointerUp={(e) => { drag.current = null; if (e.currentTarget.hasPointerCapture(e.pointerId)) e.currentTarget.releasePointerCapture(e.pointerId); }}
        onPointerLeave={() => { if (!drag.current) setHover(null); }}
        onWheel={(e) => { const r = svgRef.current?.getBoundingClientRect(); if (!r) return; const x = ((e.clientX - r.left) / r.width) * W; if (x < PL || x > right) return; e.preventDefault(); zoomAt(e.deltaY > 0 ? 1.18 : 1 / 1.18, from + Math.floor(n / 2)); }}>
        <defs><clipPath id={clip}><rect x={PL} y={PT - 4} width={PLOT_W} height={H - PT - PB + 4} /></clipPath></defs>
        {[0, 1, 2, 3, 4].map((k) => { const p = range.lo + ((range.hi - range.lo) * k) / 4; return <g key={k}><line x1={PL} x2={right} y1={Y(p)} y2={Y(p)} stroke="var(--border)" /><text x={right + 6} y={Y(p) + 3} fontSize={10}>{p.toFixed(p < 1 ? 6 : 2)}</text></g>; })}
        <g clipPath={`url(#${clip})`}>
          {primary && (
            <>
              <rect x={zx(primary.zone_index)} y={Y(num(primary.hi))} width={Math.max(2, right - zx(primary.zone_index))} height={Math.max(3, Y(num(primary.lo)) - Y(num(primary.hi)))} fill={tone} fillOpacity={0.18} stroke={tone} strokeWidth={1.4} />
              <line x1={zx(primary.zone_index)} x2={right} y1={Y(num(primary.invalidation))} y2={Y(num(primary.invalidation))} stroke="var(--text-muted)" strokeWidth={1.4} strokeDasharray="6 4" />
            </>
          )}
          {levels.map((v) => <line key={v.tag} x1={PL} x2={right} y1={Y(num(v.price))} y2={Y(num(v.price))} stroke="var(--caution)" strokeDasharray="1 4" strokeWidth={1.3} />)}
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
            const label = `impulse${primary.range_x_atr != null ? ` ${primary.range_x_atr}×ATR` : ''}`;
            const rawY = bull ? Y(g.h[primary.impulse_index]) - 6 : Y(g.l[primary.impulse_index]) + 16;
            const labelY = Math.max(PT + 11, Math.min(priceBottom - 4, rawY));
            const labelW = label.length * 6 + 8;
            return (
              <>
                <rect x={X(primary.impulse_index) - step / 2} y={PT} width={step} height={priceBottom - PT} fill={tone} fillOpacity={0.1} />
                <rect x={X(primary.impulse_index) - labelW / 2} y={labelY - 11} width={labelW} height={14} rx={3} fill="var(--surface-1)" stroke="var(--border-strong)" />
                <text x={X(primary.impulse_index)} y={labelY} textAnchor="middle" fill="var(--text)" fontSize={10}>{label}</text>
              </>
            );
          })()}
        </g>
        {marginChips.map((chip) => (
          <g key={chip.key}>
            <rect x={right + 2} y={chip.y - 8} width={PR - 4} height={14} rx={3} fill="var(--surface-1)" stroke="var(--border-strong)" />
            <text x={right + 6} y={chip.y + 2} fill={chip.color} fontSize={10}>{chip.label}</text>
          </g>
        ))}
        <line x1={PL} x2={right} y1={yLast} y2={yLast} stroke="var(--text)" strokeWidth={0.7} strokeDasharray="2 3" />
        <rect x={right + 2} y={yLast - 9} width={PR - 4} height={18} rx={3} fill="var(--text)" />
        <text x={right + (PR - 4) / 2 + 2} y={yLast + 4} textAnchor="middle" fill="var(--bg)" fontSize={10}>{groupIN(detail.last)}</text>
        {hv !== null && c[hv] && (
          <g pointerEvents="none">
            <rect x={PL + 4} y={PT + 4} width={190} height={hNote ? 54 : 38} rx={5} fill="var(--surface-1)" stroke="var(--border-strong)" />
            <text x={PL + 10} y={PT + 18} fontSize={10}>{utcTime(c[hv].t)} UTC{hNote ? ` · ${hNote}` : ''}</text>
            <text x={PL + 10} y={PT + 32} fontSize={10} fill="var(--text-muted)">O {groupIN(c[hv].o)} H {groupIN(c[hv].h)} L {groupIN(c[hv].l)} C {groupIN(c[hv].c)}</text>
          </g>
        )}
      </svg>
    </div>
  );
}

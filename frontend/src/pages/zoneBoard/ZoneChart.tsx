import type { Detail, Zone } from './types';
import { groupIN, istTime, num } from './types';

type Dir = 'bullish' | 'bearish';

/** The selected stock's completed 5-minute candles with VWAP, its zones, swing support / resistance and the invalidation line. Positions are computed from the API's price strings; labels print the strings themselves. */
export function ZoneChart({ detail, direction }: { detail: Detail; direction: Dir }) {
  const W = 780, H = 430, pl = 8, pr = 74, pt = 14, pb = 24;
  const c = detail.candles;
  const n = c.length;
  const primary: Zone | undefined = detail.live_zones[direction];
  const bull = direction === 'bullish';
  const tone = bull ? 'var(--positive)' : 'var(--negative)';
  const o = c.map((x) => num(x.o)), h = c.map((x) => num(x.h)), l = c.map((x) => num(x.l)), cl = c.map((x) => num(x.c));
  let lo = Math.min(...l, primary ? num(primary.lo) : Infinity), hi = Math.max(...h, primary ? num(primary.hi) : -Infinity);
  const pad = (hi - lo) * 0.06 || 1;
  lo -= pad; hi += pad;
  const X = (i: number) => pl + ((i + 0.5) * (W - pl - pr)) / n;
  const Y = (p: number) => pt + ((hi - p) / (hi - lo)) * (H - pt - pb);
  const bw = ((W - pl - pr) / n) * 0.62;
  const right = W - pr;
  const hours = c.map((x, i) => (istTime(x.t).endsWith(':00') ? i : -1)).filter((i) => i >= 0);
  const others = detail.zones.filter((z) => z.direction === direction && (!primary || z.zone_time !== primary.zone_time));
  const yLast = Y(num(detail.last));
  const vwapPts = detail.vwap.map((v, i) => (v === null ? null : `${X(i).toFixed(1)},${Y(num(v)).toFixed(1)}`)).filter(Boolean).join(' ');
  const levels = [
    ...detail.levels.resistance.map((x, i) => ({ ...x, tag: `R${i + 1}` })),
    ...detail.levels.support.map((x, i) => ({ ...x, tag: `S${i + 1}` })),
  ];
  const zx = (z: Zone) => X(Math.max(0, z.zone_index)) - bw / 2;
  const zEnd = (z: Zone) => (z.status === 'mitigated' && z.touch_index !== null ? X(z.touch_index) : right);
  return (
    <svg className="zb-chart" viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`${detail.symbol} completed 5-minute candles with VWAP and ${direction} zones`}>
      {hours.map((i, k) => (k % 2 === 0 ? <rect key={`b${i}`} x={X(i) - bw} y={pt} width={Math.min(X(Math.min(n - 1, i + 12)) - X(i), right - X(i))} height={H - pt - pb} fill="var(--surface-2)" opacity={0.6} /> : null))}
      {hours.map((i) => <text key={`t${i}`} x={X(i)} y={H - 8} textAnchor="middle">{istTime(c[i].t)}</text>)}
      {[0, 1, 2, 3, 4].map((k) => { const p = lo + ((hi - lo) * k) / 4; return <g key={k}><line x1={pl} x2={right} y1={Y(p)} y2={Y(p)} stroke="var(--border)" /><text x={right + 6} y={Y(p) + 3}>{p.toFixed(2)}</text></g>; })}
      {others.map((z, i) => (
        <rect key={`z${i}`} x={zx(z)} y={Y(num(z.hi))} width={Math.max(2, zEnd(z) - zx(z))} height={Math.max(2, Y(num(z.lo)) - Y(num(z.hi)))}
          fill={tone} fillOpacity={z.status === 'mitigated' ? 0.06 : 0.12} stroke={tone} strokeOpacity={0.5} strokeDasharray={z.status === 'mitigated' ? '3 3' : undefined} />
      ))}
      {primary && (
        <>
          <rect x={zx(primary)} y={Y(num(primary.hi))} width={right - zx(primary)} height={Math.max(3, Y(num(primary.lo)) - Y(num(primary.hi)))} fill={tone} fillOpacity={0.18} stroke={tone} strokeWidth={1.4} />
          <line x1={zx(primary)} x2={right} y1={Y(num(primary.invalidation))} y2={Y(num(primary.invalidation))} stroke="var(--text-muted)" strokeWidth={1.4} strokeDasharray="6 4" />
          <text x={zx(primary) + 4} y={Y(num(primary.invalidation)) + (bull ? 12 : -5)}>invalidation: close {bull ? 'below' : 'above'} {groupIN(primary.invalidation)}</text>
        </>
      )}
      {levels.map((v) => (
        <g key={v.tag}>
          <line x1={pl} x2={right} y1={Y(num(v.price))} y2={Y(num(v.price))} stroke="var(--caution)" strokeDasharray="1 4" strokeWidth={1.3} />
          <text x={right - 4} y={Y(num(v.price)) - 4} textAnchor="end" fill="var(--caution)">{v.tag} {groupIN(v.price)}</text>
        </g>
      ))}
      {vwapPts && <polyline fill="none" stroke="var(--link)" strokeWidth={1.4} strokeDasharray="5 3" points={vwapPts} />}
      {c.map((x, i) => {
        const up = cl[i] >= o[i];
        const col = up ? 'var(--positive)' : 'var(--negative)';
        return (
          <g key={x.t}>
            <line x1={X(i)} x2={X(i)} y1={Y(h[i])} y2={Y(l[i])} stroke={col} />
            <rect x={X(i) - bw / 2} y={Y(Math.max(o[i], cl[i]))} width={bw} height={Math.max(1, Math.abs(Y(o[i]) - Y(cl[i])))} fill={col} />
          </g>
        );
      })}
      {primary && primary.zone_index >= 0 && (
        <>
          <rect x={X(primary.zone_index) - bw - 2} y={Y(h[primary.zone_index]) - 3} width={bw * 2 + 4} height={Y(l[primary.zone_index]) - Y(h[primary.zone_index]) + 6} fill="none" stroke="var(--text)" strokeWidth={1.2} />
          <text x={X(primary.zone_index) + 10} y={bull ? Y(num(primary.hi)) - 8 : Y(num(primary.lo)) + 16} fill="var(--text)" fontWeight={500}>OB {groupIN(bull ? primary.hi : primary.lo)}</text>
        </>
      )}
      {primary && primary.impulse_index >= 0 && <text x={X(primary.impulse_index)} y={bull ? Y(h[primary.impulse_index]) - 6 : Y(l[primary.impulse_index]) + 14} textAnchor="middle">impulse</text>}
      <line x1={pl} x2={right} y1={yLast} y2={yLast} stroke="var(--text)" strokeWidth={0.7} strokeDasharray="2 3" />
      <circle cx={X(n - 1)} cy={yLast} r={7} fill="none" stroke={tone} strokeWidth={2} />
      <circle cx={X(n - 1)} cy={yLast} r={3} fill={tone} />
      <rect x={right + 2} y={yLast - 9} width={68} height={18} rx={3} fill="var(--text)" />
      <text x={right + 36} y={yLast + 4} textAnchor="middle" fill="var(--bg)">{groupIN(detail.last)}</text>
    </svg>
  );
}

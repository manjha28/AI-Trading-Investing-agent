import type { Card } from './types';
import { groupIN, num } from './types';

/** Volume at price for one card: up-volume bars grow from the left, down-volume bars from the right, the zone is boxed, and the last price sits in a pill. Geometry only; every figure shown is the API's string. */
export function ZoneProfile({ card, big }: { card: Card; big: boolean }) {
  const p = card.profile;
  if (!p) return <p className="zb-empty">Volume at price is not available for this stock.</p>;
  const W = big ? 560 : 200;
  const H = big ? 190 : 118;
  const lo = num(p.low);
  const hi = num(p.high);
  const n = p.up.length;
  const span = hi - lo || 1;
  const Y = (v: number) => H - 4 - ((v - lo) / span) * (H - 8);
  const mx = Math.max(1, ...p.up.map((u, i) => u + p.down[i]));
  const room = W - 70;
  const bull = card.zone.direction === 'bullish';
  const zoneTop = Y(num(card.zone.hi));
  const zoneH = Math.max(2, Y(num(card.zone.lo)) - zoneTop);
  const yLast = Y(num(card.last));
  return (
    <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`Volume at price for ${card.symbol} with its ${card.zone.direction} zone ${card.zone.lo} to ${card.zone.hi}`}>
      {p.up.map((u, i) => {
        const y0 = Y(lo + (i + 1) * (span / n));
        const h = Math.max(1.5, Y(lo + i * (span / n)) - y0 - 1.2);
        return (
          <g key={i} opacity={i === p.poc ? 0.95 : 0.5}>
            <rect x={0} y={y0} width={(u / mx) * room * 0.62} height={h} fill="var(--positive)" />
            <rect x={W - 70 - (p.down[i] / mx) * room * 0.38} y={y0} width={(p.down[i] / mx) * room * 0.38} height={h} fill="var(--negative)" />
          </g>
        );
      })}
      <rect x={0} y={zoneTop} width={W} height={zoneH} fill={bull ? 'var(--positive)' : 'var(--negative)'} fillOpacity={0.16} stroke={bull ? 'var(--positive)' : 'var(--negative)'} strokeDasharray="3 2" />
      <line x1={0} x2={W} y1={yLast} y2={yLast} stroke="var(--text)" strokeDasharray="3 3" />
      <rect x={W - 66} y={yLast - 8} width={64} height={16} rx={3} fill="var(--text)" />
      <text x={W - 34} y={yLast + 3.5} textAnchor="middle" fill="var(--bg)" fontWeight={600}>{groupIN(card.last)}</text>
    </svg>
  );
}

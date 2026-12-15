import { useCallback, useEffect, useMemo, useState } from 'react';
import { apiRequest } from '../api';
import type { Instrument } from './researchTypes';
import { Chip, DataTable, type Column } from '../components/ui/kit';
import { formatIST } from '../lib/formatIST';
import { tickPrice } from '../lib/formatPrice';
import { cardState } from '../lib/cardState';

export type Levels = {
  status: string; reason?: string; entry_status?: string; selected_setup?: string; breakout_trigger?: string | null; stop_reason?: string; stop_method?: string; explanation?: string; direction?: string; technical_score?: number; market_regime?: string; risk_reward?: Record<string, number>;
  entry_zone?: { low: string; high: string }; stop?: string; reference_close?: string; prior_high_reference?: string; entry_label?: string; ready_to_buy?: boolean; r_definition?: string; watch_band?: { low: string; high: string; label: string } | null; event_gate?: string; gates?: { event_calendar_note?: string; liquidity?: { reason: string } };
  pivot_support?: { name: string; price: string } | null; pivot_resistance?: { name: string; price: string } | null; pivots?: Record<string, Record<string, string>> | null;
  targets?: { label: string; price: string; risk_reward?: number; basis?: string }[]; derivation?: { rule: string; inputs: Record<string, number>; tick: string };
  timing?: Timing | null;
};
/** When the first target and the stop are expected to be hit, from the stock's own history (an estimate, not a promise). */
export type TimingPart = { chance_pct: number; sessions: number | null; by: string | null; range: [number, number] | null };
export type Timing = { target: TimingPart; stop: TimingPart; neither_pct: number; window_sessions: number; sample: number; from: string; basis: string };
/** One buy call followed on the daily bars after it (Our calls). */
export type CallNote = { on: string; kind: string; text: string; horizon?: string };
/** One locked buy call: its entry band, stop and targets are fixed when it is first shown, and it is followed on the daily bars until it ends (Our calls). */
export type Call = {
  id?: string; instrument_id: string; symbol: string | null; name: string | null; venue?: string | null; horizon: string; verdict: string; called_on: string;
  status: 'waiting' | 'open' | 'book_profit' | 'target_hit' | 'booked_exit' | 'stop_hit' | 'time_up' | 'expired' | 'cancelled' | 'exit_early' | 'withdrawn';
  status_text: string; result: 'right' | 'wrong' | 'open' | 'no_trade';
  entry?: number | null; zone_low?: number | null; zone_high?: number | null; stop?: number | null; stop_now?: number | null; target?: number | null; target2?: number | null;
  entry_by?: string | null; filled_on?: string | null; booked_on?: string | null; exit_on?: string | null; now_price?: number | null; exit?: number | null;
  return_pct?: number | null; timing?: Timing | null; notes?: CallNote[]; part_book?: boolean;
};
type HorizonRecord = { calls: number; open: number; closed: number; right: number; hit_rate_pct: number | null; avg_return_pct: number | null; no_trade: number };
type Tracked = { calls: Call[]; summary: { calls: number; open?: number; resolved: number; right: number; hit_rate_pct: number | null; rule: string; by_horizon?: Record<string, HorizonRecord> } | null; disclaimer?: string };
const ACTIVE_CALL = new Set(['waiting', 'open', 'book_profit']);
const IN_TRADE = new Set(['open', 'book_profit']);
export type WinConfidence = { line: string; band?: string | null; band_label?: string | null; tooltip?: string | null; expected_r?: number | null };
export type Confidence = { score: number; win_confidence?: WinConfidence | null; band: string; kind?: 'factor_v2'; label?: string; grade?: string | null; measured_line?: string | null; factor_rank?: { rank: number; of: number; composite: number; percentile: number; as_of?: string; universe_size?: number; text: string } | null; setup?: { label: string; checks: { key: string; label: string; result: string; reason: string; veto: boolean }[]; failed_vetoes: string[] }; note: string; parts: { key: string; label: string; value: number; weight: number }[]; horizon?: string };
/** Engine v4: one decision and one confidence (0-100) per horizon, blended from every earlier version (which keep running). */
export type EnginePart = { key: string; label: string; value: number | null; weight: number; used: boolean; note?: string };
export type EngineHorizon = { decision: string; label: string; confidence: number | null; band: string | null; why?: string[]; parts?: EnginePart[] };
export type Engine = { version: string; horizons: Record<string, EngineHorizon>; headline: ({ horizon: string } & EngineHorizon) | null };
type HorizonRec = { recommendation: string | null; verdict?: string | null; score: number | null; confidence: number | null; buy_confidence?: Confidence | null; why_not: string[]; data_note?: string | null };
type Bucket = 'buy' | 'setup_waiting' | 'in_trade' | 'radar' | 'hold' | 'no_new_entry' | 'stale_data' | 'not_enough_data';
export type PriceBlock = { value: string; kind: 'ltp' | 'close'; as_of: string | null; change: string | null; change_pct: string | null; stale: boolean };
export type Row = {
  price?: PriceBlock | null;
  instrument_id: string; symbol: string; name: string; held: boolean; quantity: string | null; bucket: Bucket; action: string; researched_at: string | null; stale: boolean;
  horizons: Record<string, HorizonRec>; levels: Record<string, Levels | null>; last_close?: string | null; confidence?: Confidence | null; researching?: boolean; data_note?: string | null; radar_reasons?: string[] | null;
  /** Same-day relative ranking from the ML screener (research_scoring's lenses, z-scored and combined) - a filter, not a forecast. null when the stock wasn't rankable today. */
  ml_composite_score?: number | null; ml_rank?: number | null;
  engine?: Engine | null;
  /** Buy calls on this stock that are still open (waiting for entry or in the trade), whatever today's bucket says. */
  calls?: Call[]; verdict_as_of?: string | null;
  /** A locked call decides this card: its levels are the call's own and do not change until it ends. */
  locked?: boolean; call_notes?: CallNote[] | null;
};
type Coverage = { universe: number; researched_current: number; stale: number; never_researched: number; last_research_at: string | null; universe_rule: string; schedule: string };
type Report = { tracked_calls?: Tracked; coverage?: Coverage; as_of: string; buckets: Record<Bucket, Row[]>; counts: Record<Bucket, number>; scope: string; disclaimer: string; researching?: string[] };

const HORIZONS = ['swing', 'positional', 'long_term'] as const;
const HORIZON_NAME: Record<string, string> = { swing: 'Swing', positional: 'Positional', long_term: 'Long-term' };
const HORIZON_SPAN: Record<string, string> = { swing: 'days to weeks', positional: 'weeks to months', long_term: 'months to years' };
const TABS: { key: Bucket | 'all'; label: string }[] = [
  { key: 'all', label: 'All' }, { key: 'buy', label: 'Buy now' }, { key: 'setup_waiting', label: 'Wait for entry' }, { key: 'in_trade', label: 'In trade' }, { key: 'radar', label: 'Radar' }, { key: 'hold', label: 'Hold' }, { key: 'no_new_entry', label: 'No new entry' }, { key: 'stale_data', label: 'Not current' }, { key: 'not_enough_data', label: 'Needs data' },
];
const REC_TEXT: Record<string, string> = { BUY: 'Buy', HOLD: 'Hold', AVOID: 'Avoid', WAIT: 'Wait', INSUFFICIENT_EVIDENCE: 'No data' };
const VERDICT_TEXT: Record<string, string> = { buy_now: 'Buy now', buy_on_trigger: 'On trigger', watch: 'Watch', not_now: 'Not now', avoid: 'Avoid' };
const BUY_VERDICTS = new Set(['buy_now', 'buy_on_trigger']);
/** Phase 7: the stock verdict's own word for this horizon, when the flag is on; otherwise the older BUY/HOLD/AVOID recommendation. */
const horizonText = (h: HorizonRec): string => (h.verdict && VERDICT_TEXT[h.verdict]) || REC_TEXT[h.recommendation ?? ''] || '—';
/** Buy-like for this horizon: the stock verdict alone when it is present, never v2's recommendation too - v3 does not depend on v2 to decide this. */
const isBuyLike = (h: HorizonRec | null | undefined): boolean => (h?.verdict ? BUY_VERDICTS.has(h.verdict) : h?.recommendation === 'BUY');
/** The engine's call decides when it exists; older stored reports fall back to the earlier versions. */
export const buyLike = (row: Row, h: string): boolean => { if (row.calls?.some((c) => c.horizon === h && ACTIVE_CALL.has(c.status))) return true; const e = row.engine?.horizons?.[h]; return e ? BUY_VERDICTS.has(e.decision) : isBuyLike(row.horizons[h]); };
const callText = (row: Row, h: string): string => row.engine?.horizons?.[h]?.label ?? (row.horizons[h] ? horizonText(row.horizons[h]) : '—');
const DECISION_TONE: Record<string, 'positive' | 'negative' | 'caution' | 'info' | 'neutral'> = { buy_now: 'positive', buy_on_trigger: 'positive', watch: 'info', review_exit: 'caution', avoid: 'negative', not_assessable: 'neutral' };
const POLL_FAST_MS = 15_000;
const POLL_SLOW_MS = 300_000;

export const inr = (v?: string | number | null) => (v == null ? '—' : `₹${tickPrice(v)}`);
export const when = (iso: string | null) => formatIST(iso, 'not yet');
export const bandClass = (band?: string) => (band === 'High' ? 'good' : band === 'Medium' ? 'mid' : 'bad');

/** The calibration band is shown only when the stored validation says the buckets separate; otherwise the number stands alone, marked Unproven. */
export function shownBand(conf: Confidence): string | null {
  const w = conf.win_confidence;
  return w?.band_label && !/not yet separating|unproven/i.test(w.band_label) ? (w.band ?? w.band_label) : null;
}

/** "Win rate 50% · 118 past setups": the one short evidence chip; the full sentence lives in the Why fold. */
export function evidenceChip(conf: Confidence | null | undefined): { text: string; title: string | undefined } | null {
  const w = conf?.win_confidence;
  if (!w?.line) return null;
  const pct = /win rate\s+(\d+(?:\.\d+)?)%/i.exec(w.line)?.[1]; const n = /based on\s+(\d+)/i.exec(w.line)?.[1];
  return { text: pct && n ? `Win rate ${pct}% · ${n} past setups` : w.line.slice(0, 40), title: w.tooltip ?? undefined };
}

export function WinLine({ conf }: { conf: Confidence }) {          // the full sentence, shown inside the Why fold
  const w = conf.win_confidence;
  if (!w?.line) return null;
  return <p className="rt-note rt-measured" title={w.tooltip ?? undefined}>{w.line}{w.band_label ? ` · ${w.band_label}` : ''}{w.expected_r != null ? ` · expected ${w.expected_r > 0 ? '+' : ''}${w.expected_r.toFixed(2)}R` : ''}</p>;
}

/** Nexus v2: no calibrated confidence exists, so the ring is filled to the universe percentile rank (an objective fact, not a win probability)
 *  and coloured by the setup grade (A/B/C from the vetoes and soft-fail checks), not a confidence band. */
export function RankRing({ conf }: { conf: Confidence }) {
  const pct = conf.factor_rank?.percentile ?? 0;
  const grade = conf.grade ?? null;
  const cls = grade === 'A' ? 'good' : grade === 'B' ? 'mid' : grade === 'C' ? 'bad' : 'neutral';
  const r = 26; const c = 2 * Math.PI * r;
  return <div className={`rt-ring rt-ring-${cls}`} role="img" aria-label={`Percentile rank ${Math.round(pct)}, setup grade ${grade ?? 'not ready'}; ${conf.factor_rank?.text ?? 'factor rank unavailable'}`}>
    <div className="rt-ring-dial">
      <svg viewBox="0 0 64 64" aria-hidden="true"><circle cx="32" cy="32" r={r} className="rt-ring-bg" /><circle cx="32" cy="32" r={r} className="rt-ring-fg" strokeDasharray={`${(pct / 100) * c} ${c}`} transform="rotate(-90 32 32)" /></svg>
      <b>{Math.round(pct)}</b>
    </div>
    <small>{grade ? `Grade ${grade}` : conf.setup?.label ?? 'Not ready'}</small>
  </div>;
}

export function Ring({ score, band }: { score: number; band: string | null }) {
  const r = 26; const c = 2 * Math.PI * r;
  return <div className={`rt-ring rt-ring-${band ? bandClass(band) : 'neutral'}`} role="img" aria-label={`Score ${Math.round(score)} out of 100, ${band ?? 'unproven'}`}>
    <div className="rt-ring-dial">
      <svg viewBox="0 0 64 64" aria-hidden="true"><circle cx="32" cy="32" r={r} className="rt-ring-bg" /><circle cx="32" cy="32" r={r} className="rt-ring-fg" strokeDasharray={`${(score / 100) * c} ${c}`} transform="rotate(-90 32 32)" /></svg>
      <b>{Math.round(score)}</b>
    </div>
    <small>{band ?? 'Unproven'}</small>
  </div>;
}

/** The one number on a card: how strongly everything the app knows supports this call. */
export function ConfidenceRing({ eng }: { eng: EngineHorizon }) {
  const r = 26; const c = 2 * Math.PI * r; const v = eng.confidence;
  return <div className={`rt-ring rt-ring-${eng.band ? bandClass(eng.band) : 'neutral'}`} role="img" aria-label={v == null ? 'Confidence not available' : `Confidence ${v} out of 100, ${eng.band}`}>
    <div className="rt-ring-dial">
      <svg viewBox="0 0 64 64" aria-hidden="true"><circle cx="32" cy="32" r={r} className="rt-ring-bg" /><circle cx="32" cy="32" r={r} className="rt-ring-fg" strokeDasharray={`${((v ?? 0) / 100) * c} ${c}`} transform="rotate(-90 32 32)" /></svg>
      <b>{v ?? '—'}</b>
    </div>
    <small>Confidence</small>
  </div>;
}

export function EngineWhy({ eng }: { eng: EngineHorizon }) {
  return <>
    {(eng.why ?? []).length > 0 && <ul className="rt-checks">{(eng.why ?? []).map((w) => <li key={w}>{w}</li>)}</ul>}
    <ul className="rt-parts">{(eng.parts ?? []).map((p) => <li key={p.key}><span>{p.label}<small> · {p.used ? `${Math.round(p.weight * 100)}% weight` : p.note ?? 'not available'}</small></span><div className="rt-bar"><i style={{ width: `${p.value ?? 0}%` }} /></div><b>{p.used && p.value != null ? p.value : '—'}</b></li>)}</ul>
    {!eng.parts && <p className="rt-note">Loading the details…</p>}
    <p className="rt-note">One score from everything the app knows about this stock: research evidence, agreement between the app&apos;s rankings, how similar past setups did, setup quality and data completeness. Missing inputs pull it toward 50. Not a probability of profit.</p>
  </>;
}

function PriceLine({ price }: { price: PriceBlock | null | undefined }) {
  if (!price) return <div className="rt-priceline"><b className="rt-price rt-price-none" title="No stored price for this stock">—</b></div>;
  const ch = Number(price.change); const known = price.change !== null && Number.isFinite(ch);
  const asOf = price.as_of ? (price.kind === 'ltp' ? `as of ${formatIST(price.as_of).replace(/^.*?,\s*/, '')}` : `close ${new Date(price.as_of).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', timeZone: 'Asia/Kolkata' })}`) : (price.kind === 'ltp' ? 'live' : 'last close');
  return <div className={`rt-priceline${price.stale ? ' stale' : ''}`}>
    <b className="rt-price" title={price.kind === 'ltp' ? 'Live price' : 'Last close'}>{inr(price.value)}</b>
    {known && <span className={`rt-change ${ch >= 0 ? 'rt-pos' : 'rt-neg'}`}>{ch >= 0 ? '+' : '−'}{inr(String(Math.abs(ch)))}{price.change_pct ? ` (${Number(price.change_pct) >= 0 ? '+' : '−'}${Math.abs(Number(price.change_pct)).toFixed(2)}%)` : ''}</span>}
    <small className="rt-asof">{asOf}{price.stale ? ' · stale' : ''}</small>
  </div>;
}

/** Horizontal price ladder: stop, entry zone, last close and targets drawn to scale. */
export function Ladder({ levels, lastClose }: { levels: Levels; lastClose?: string | null }) {
  const stop = Number(levels.stop); const lo = Number(levels.entry_zone?.low); const hi = Number(levels.entry_zone?.high); const close = Number(lastClose ?? levels.reference_close);
  const targets = (levels.targets ?? []).map((t) => ({ ...t, v: Number(t.price) }));
  const max = Math.max(...targets.map((t) => t.v), hi); const min = stop; const span = Math.max(max - min, 1e-9);
  const pos = (v: number) => `${Math.min(100, Math.max(0, ((v - min) / span) * 100))}%`;
  return <div className="rt-ladder" role="img" aria-label={`Stop ${inr(stop)}, entry ${inr(lo)} to ${inr(hi)}, targets ${targets.map((t) => inr(t.v)).join(', ')}`}>
    <div className="rt-ladder-track">
      <div className="rt-ladder-risk" style={{ left: '0%', width: pos(lo) }} />
      <div className="rt-ladder-zone" style={{ left: pos(lo), width: `calc(${pos(hi)} - ${pos(lo)})` }} />
      <div className="rt-ladder-reward" style={{ left: pos(hi), width: `calc(100% - ${pos(hi)})` }} />
      <i className="rt-pin rt-pin-stop" style={{ left: pos(stop) }} /><i className="rt-pin rt-pin-close" style={{ left: pos(close) }} />
      {targets.map((t) => <i key={t.label} className="rt-pin rt-pin-target" style={{ left: pos(t.v) }} />)}
    </div>
    <ul className="rt-ladder-keys">
      <li className="bad"><small>Stop</small><b>{inr(levels.stop)}</b></li>
      <li className="mid"><small>{cardState(levels, lastClose).kind === 'in_band' ? 'In the band: limit between' : 'Wait, then limit between'}</small><b className="rt-range"><span>{inr(levels.entry_zone?.low)}</span><span>– {inr(levels.entry_zone?.high)}</span></b></li>
      {[0, 1, 2].map((n) => { const t = levels.targets?.[n]; return <li key={n} className="good" title={t?.basis}><small>Target {t?.label ?? `T${n + 1}`}{t?.risk_reward ? ` · ${t.risk_reward}R` : ''}</small><b>{inr(t?.price)}</b></li>; })}
    </ul>
    {levels.timing && <TimingLine timing={levels.timing} />}
  </div>;
}

const dayText = (iso: string | null | undefined) => (iso ? new Date(`${iso}T00:00:00`).toLocaleDateString('en-IN', { day: 'numeric', month: 'short' }) : '—');
/** "Target expected in about 9 sessions (by 28 Dec) in 54% of similar moves; stop in about 4 (31%)". */
export function timingText(t: Timing | null | undefined): string | null {
  if (!t) return null;
  const part = (name: string, p: TimingPart) => (p.sessions == null ? `${name} not reached in ${t.window_sessions} sessions in similar moves` : `${name} in about ${p.sessions} sessions (by ${dayText(p.by)}) in ${p.chance_pct}% of similar moves`);
  return `${part('Target', t.target)}; ${part('stop', t.stop)}.`;
}
export function TimingLine({ timing }: { timing: Timing }) {
  return <p className="rt-note rt-timing" title={`${timing.basis} ${timing.neither_pct}% hit neither within ${timing.window_sessions} sessions. Sample: ${timing.sample} days.`}><b>Expected:</b> {timingText(timing)}</p>;
}

/** The price a card is judged on: the price it shows (today's quote or the latest close), unless that is stale; then the close the research used. */
export const cardPrice = (row: Row): string | null | undefined => (row.price && !row.price.stale ? row.price.value : row.last_close);

/** "Buy now" means the price is inside the buy range of a BUY horizon; anything else waits. `gap` is how far the price is from the nearest range (a share of the price);
 *  Infinity when no range is waiting to be reached (for example the first target is already below the price). The positional horizon is preferred when it qualifies. */
export function entryFor(row: Row): { horizon: string | undefined; inRange: boolean; gap: number } {
  const buys = HORIZONS.filter((h) => buyLike(row, h)).sort((a, b) => Number(b === 'positional') - Number(a === 'positional'));
  const price = cardPrice(row);
  const states = buys.map((h) => ({ h, kind: cardState(row.levels[h], price).kind }));
  const inside = states.find((s) => s.kind === 'in_band');
  if (inside) return { horizon: inside.h, inRange: true, gap: 0 };
  const waits = states.filter((s) => s.kind === 'above_band' || s.kind === 'below_band').map((s) => {
    const zone = row.levels[s.h]?.entry_zone; const p = Number(price ?? row.levels[s.h]?.reference_close);
    return { h: s.h, gap: Math.abs(p - Number(s.kind === 'above_band' ? zone?.high : zone?.low)) / p };
  }).sort((a, b) => a.gap - b.gap);
  return waits.length ? { horizon: waits[0].h, inRange: false, gap: waits[0].gap } : { horizon: buys[0], inRange: false, gap: Infinity };
}

/** The horizon a card opens on; the list is sorted by exactly the number shown for it. */
export function displayedHorizon(row: Row): string | undefined {
  return entryFor(row).horizon;
}
export function displayedScore(row: Row): number {
  const h = displayedHorizon(row);
  const ec = h ? row.engine?.horizons?.[h]?.confidence : row.engine?.headline?.confidence;
  if (ec != null) return ec;
  const c = (h ? row.horizons[h]?.buy_confidence : null) ?? row.confidence;
  return c ? c.score : -1;
}
export function sortByDisplayedScore(rows: Row[]): Row[] {
  return [...rows].sort((a, b) => displayedScore(b) - displayedScore(a) || (b.confidence?.score ?? 0) - (a.confidence?.score ?? 0) || a.symbol.localeCompare(b.symbol));
}

function BuyCard({ row, onOpen, showAction = false, waiting = false }: { row: Row; onOpen: (row: Row) => void; showAction?: boolean; waiting?: boolean }) {
  const buyHorizons = HORIZONS.filter((h) => buyLike(row, h));
  const [chosen, setHorizon] = useState<string | null>(null);
  const horizon = chosen ?? displayedHorizon(row) ?? 'positional';
  const price = cardPrice(row);
  const active = HORIZONS.includes(horizon as never) ? horizon : buyHorizons[0];                // any horizon can be opened: a Hold or Avoid horizon explains itself instead of being a dead button
  const conf = row.horizons[active]?.buy_confidence ?? row.confidence;
  const levels = row.levels[active];
  const eng = row.engine?.horizons?.[active];
  const evid = eng ? null : evidenceChip(conf);
  return <article className={`rt-buy${showAction ? ` rt-buy-${row.bucket}` : ''}${waiting ? ' rt-buy-waiting' : ''}`}>
    <header className="rt-head">
      <div className="rt-head-id"><button type="button" className="rt-sym" onClick={() => onOpen(row)} title={row.symbol}>{row.symbol}</button><span className="rt-name" title={row.name}>{row.name}</span></div>
      {eng ? <ConfidenceRing eng={eng} /> : conf && (conf.kind === 'factor_v2' ? <RankRing conf={conf} /> : <Ring score={conf.score} band={shownBand(conf)} />)}
    </header>
    <PriceLine price={row.price} />
    <div className="rt-chips">{evid && <span className="rt-chip rt-chip-evidence" title={evid.title}>{evid.text}</span>}{row.held && <span className="rt-chip rt-chip-held" title={`You hold ${row.quantity}`}>In portfolio</span>}{row.stale && <span className="rt-chip rt-chip-warn">Not current</span>}<CallChips calls={row.calls} /></div>
    <div className="rt-seg" role="tablist" aria-label={`${row.symbol} horizon`}>
      {HORIZONS.map((h) => {
        const on = buyLike(row, h);
        const text = callText(row, h);
        return <button key={h} type="button" role="tab" aria-selected={active === h} className={active === h ? 'active' : ''} onClick={() => setHorizon(h)} title={on ? HORIZON_SPAN[h] : `${text} on this horizon`}>
          {HORIZON_NAME[h]}<small>{text}</small></button>;
      })}
    </div>
    <div className="rt-slot-status">{showAction && levels?.status !== 'available' && <p className="rt-setup rt-action" title={[row.action, ...(row.radar_reasons ?? [])].join(' · ')}>{row.action}{row.radar_reasons?.[0] ? ` · ${row.radar_reasons[0]}` : ''}</p>}{levels?.status === 'available' && <p className="rt-setup"><span className={`rt-chip ${cardState(levels, price).kind === 'in_band' ? 'rt-chip-ok' : 'rt-chip-warn'}`} title={cardState(levels, price).reason ?? cardState(levels, price).label}>{cardState(levels, price).compact}</span> {levels.selected_setup && <span className="rt-chip">{levels.selected_setup.replace(/_/g, ' ').toLowerCase()}</span>}{levels.breakout_trigger && <span className="rt-chip">trigger {inr(levels.breakout_trigger)}</span>}</p>}</div>
    <div className="rt-slot-ladder">{levels?.status === 'available' ? <Ladder levels={levels} lastClose={price} /> : !buyLike(row, active)
      ? <p className="rt-note"><b>{HORIZON_NAME[active]}: {callText(row, active)}.</b> {[...(row.horizons[active]?.why_not ?? []), row.horizons[active]?.data_note].filter(Boolean).join(' · ') || 'No buy signal on this horizon, so no levels are drawn.'}</p>
      : <p className="rt-note">{levels?.reason ?? 'No levels for this horizon.'}</p>}</div>
    <div className="rt-slot-notes">{levels?.status === 'available' && <p className="rt-note">Last close {inr(levels.reference_close ?? row.last_close)}{levels.prior_high_reference ? ` · prior high ${inr(levels.prior_high_reference)}` : ''} · {HORIZON_SPAN[active]}</p>}
    {levels?.status === 'available' && levels.event_gate && <p className="rt-note"><b>Event:</b> {levels.event_gate}</p>}
    {levels?.status === 'available' && levels.gates?.event_calendar_note?.startsWith('EVENT CALENDAR UNRELIABLE') && <p className="rt-note">{levels.gates.event_calendar_note}</p>}
    {levels?.status === 'available' && (levels.pivot_support || levels.pivot_resistance) && <p className="rt-note">Pivot support {levels.pivot_support ? `${inr(levels.pivot_support.price)} (${levels.pivot_support.name})` : 'none below price'} · pivot resistance {levels.pivot_resistance ? `${inr(levels.pivot_resistance.price)} (${levels.pivot_resistance.name})` : 'none above price'}</p>}</div>
    {eng && <details className="rt-fold rt-why"><summary>{eng.confidence == null ? 'Why no score?' : `Why confidence ${eng.confidence}?`}</summary>
      <EngineWhy eng={eng} />
      {levels?.explanation && <p className="rt-note">{levels.explanation}</p>}{levels?.derivation && <p className="rt-note"><b>Levels:</b> {levels.derivation.rule}</p>}</details>}
    {!eng && conf && <details className="rt-fold rt-why"><summary>{conf.kind === 'factor_v2' ? 'Why this rank and grade?' : `Why ${Math.round(conf.score)}/100?`}</summary>
      <WinLine conf={conf} />
      {conf.measured_line && <p className="rt-note rt-measured" title="Hypothetical past results of similar setups on a survivor-free replay; not a forecast">{conf.measured_line}</p>}
      <ul className="rt-parts">{(conf.parts ?? []).map((p) => <li key={p.key}><span>{p.label}<small> · {Math.round(p.weight * 100)}% weight</small></span><div className="rt-bar"><i style={{ width: `${p.value}%` }} /></div><b>{Math.round(p.value)}</b></li>)}</ul>
      {conf.kind === 'factor_v2' && conf.setup && <ul className="rt-checks">{(conf.setup.checks ?? []).map((c) => <li key={c.key}><b>{c.result === 'pass' ? 'Pass' : c.result === 'not_evaluated' ? 'Not evaluated' : c.veto ? 'Fail (veto)' : 'Fail'}</b> {c.label}<small> · {c.reason}</small></li>)}</ul>}
      <p className="rt-note">{conf.note}{conf.kind === 'factor_v2' ? '' : ' Provisional ranking of conviction, not a probability of profit.'}</p>
      {levels?.explanation && <p className="rt-note">{levels.explanation}</p>}{levels?.derivation && <p className="rt-note"><b>Levels:</b> {levels.derivation.rule}</p>}</details>}
    {!eng && !conf && <div className="rt-why rt-why-empty" aria-hidden="true" />}
    <footer><small>Researched {when(row.researched_at)}</small><button type="button" className="rt-btn rt-ghost" onClick={() => onOpen(row)}>Full research →</button></footer>
  </article>;
}

/** One card per stock, as before. The list payload is compact, so the long derivations and the "Why" parts of THIS card are fetched when its "Why" section is opened. */
function LazyBuyCard({ row, onOpen, showAction = false, waiting = false }: { row: Row; onOpen: (row: Row) => void; showAction?: boolean; waiting?: boolean }) {
  const [full, setFull] = useState<Row | null>(null);
  const load = () => {
    if (full) return;
    void apiRequest<Row>(`/research/daily-report/${row.instrument_id}`).then((r) => { if (r && r.instrument_id === row.instrument_id) setFull(r); }).catch(() => undefined);
  };
  return <div onClickCapture={(e) => { if ((e.target as HTMLElement).closest('summary')) load(); }}><BuyCard row={full ? { ...row, ...full, price: full.price ?? row.price } : row} onOpen={onOpen} showAction={showAction} waiting={waiting} /></div>;
}

const STATUS_OF: Partial<Record<Bucket, { label: string; tone: 'positive' | 'caution' | 'info' | 'neutral'; order: number }>> = {
  in_trade: { label: 'In trade', tone: 'positive', order: -1 }, radar: { label: 'Radar', tone: 'info', order: 0 }, hold: { label: 'Hold', tone: 'positive', order: 1 }, no_new_entry: { label: 'No new entry', tone: 'neutral', order: 2 },
  stale_data: { label: 'Not current', tone: 'caution', order: 3 }, not_enough_data: { label: 'Needs data', tone: 'caution', order: 4 },
};
const REC_TONE: Record<string, 'positive' | 'negative' | 'caution' | 'info' | 'neutral'> = { BUY: 'positive', HOLD: 'info', WAIT: 'caution', AVOID: 'negative' };

/** Everything that is not a buy tile, in one table styled like the multibagger screen: one status chip, one chip per horizon, one reason. */
const reasonOf = (row: Row): string => [
  row.researching ? 'Researching…' : row.action, ...(row.radar_reasons ?? []), ...(row.call_notes ?? []).slice(-1).map((n) => `${dayText(n.on)}: ${n.text}`),
  ...HORIZONS.filter((h) => row.horizons[h]?.data_note).slice(0, 2).map((h) => `${HORIZON_NAME[h]}: ${row.horizons[h].data_note}`),
  row.data_note ?? (row.stale && !row.researching && row.researched_at ? 'A refresh is queued for tonight.' : null),
].filter(Boolean).join(' · ');

function OtherStocks({ rows, title, onOpen }: { rows: Row[]; title: string; onOpen: (row: Row) => void }) {
  const [query, setQuery] = useState('');
  const [heldOnly, setHeldOnly] = useState(false);
  const term = query.trim().toUpperCase();
  const shown = rows.filter((r) => (!term || r.symbol.toUpperCase().includes(term) || r.name.toUpperCase().includes(term)) && (!heldOnly || r.held))
    .sort((a, b) => (STATUS_OF[a.bucket]?.order ?? 9) - (STATUS_OF[b.bucket]?.order ?? 9) || a.symbol.localeCompare(b.symbol));
  const columns: Column<Row>[] = [
    { key: 'symbol', header: 'Stock', sticky: true, sortValue: (r) => r.symbol, render: (r) => <><strong>{r.symbol}</strong>{r.name !== r.symbol && <small className="ui-muted"> {r.name}</small>}</> },
    { key: 'status', header: 'Status', sortValue: (r) => STATUS_OF[r.bucket]?.order ?? 9, render: (r) => <><Chip tone={STATUS_OF[r.bucket]?.tone ?? 'neutral'}>{STATUS_OF[r.bucket]?.label ?? r.bucket}</Chip><CallChips calls={r.calls} /></> },
    { key: 'close', header: 'Last close', align: 'right', sortValue: (r) => (r.last_close == null ? null : Number(r.last_close)), render: (r) => inr(r.last_close) },
    ...HORIZONS.map((h): Column<Row> => ({ key: h, header: HORIZON_NAME[h], sortValue: (r) => r.engine?.horizons?.[h]?.confidence ?? r.horizons[h]?.score, firstSort: 'desc', render: (r) => {
      const e = r.engine?.horizons?.[h];
      if (e) return <Chip tone={DECISION_TONE[e.decision] ?? 'neutral'} title={r.horizons[h]?.data_note ?? undefined}>{e.label}</Chip>;
      const rec = r.horizons[h]?.recommendation; const text = REC_TEXT[rec ?? ''] ?? '—'; return <Chip tone={REC_TONE[rec ?? ''] ?? 'neutral'} title={r.horizons[h]?.data_note ?? undefined}>{text}</Chip>; } })),
    { key: 'held', header: 'You hold', align: 'right', sortValue: (r) => (r.held ? Number(r.quantity ?? 0) : null), render: (r) => (r.held ? Number(r.quantity ?? 0).toLocaleString('en-IN') : '—') },
    { key: 'confidence', header: 'Confidence', align: 'right', firstSort: 'desc', title: 'How strongly everything the app knows supports the call on the main horizon (0-100)', sortValue: (r) => r.engine?.headline?.confidence ?? null, render: (r) => (r.engine?.headline?.confidence == null ? '—' : <Chip tone={r.engine.headline.band === 'High' ? 'positive' : r.engine.headline.band === 'Medium' ? 'info' : 'neutral'}>{r.engine.headline.confidence}</Chip>) },
    { key: 'why', header: 'What to do', render: (r) => <span className="rt-why-cell" title={reasonOf(r)}>{reasonOf(r)}</span> },
    { key: 'when', header: 'Researched', sortValue: (r) => r.researched_at, render: (r) => <span className="ui-muted">{when(r.researched_at)}</span> },
  ];
  return <section className="rt-section" aria-label={title}>
    <div className="rt-section-head">
      <h3 className="rt-h">{title} <b className="rt-count">{shown.length}</b></h3>
      <div className="rt-v2-bar"><input type="search" placeholder="Search symbol or name" aria-label={`Search ${title}`} value={query} onChange={(e) => setQuery(e.target.value)} />
        <label><input type="checkbox" checked={heldOnly} onChange={(e) => setHeldOnly(e.target.checked)} /> Only stocks I hold</label></div>
    </div>
    <DataTable caption={title} columns={columns} rows={shown} rowKey={(r) => r.instrument_id} onRowClick={onOpen} virtualiseAbove={100} empty={rows.length ? 'No stock matches these filters.' : 'Nothing here right now.'} />
  </section>;
}

/** The mark on a stock we called a buy: stays while the call is open, whatever today's bucket says. */
export function CallChips({ calls }: { calls?: Call[] }) {
  if (!calls?.length) return null;
  return <>{calls.map((c) => <span key={c.horizon} className={`rt-chip ${IN_TRADE.has(c.status) ? 'rt-chip-ok' : 'rt-chip-call'}`} title={[`${HORIZON_NAME[c.horizon] ?? c.horizon} call of ${dayText(c.called_on)}, levels locked`, c.entry != null ? `entry ${inr(c.entry)}` : null, (c.stop_now ?? c.stop) != null ? `stop ${inr(c.stop_now ?? c.stop)}` : null, c.target != null ? `target ${inr(c.target)}` : null, c.status === 'waiting' && c.entry_by ? `entry valid until ${dayText(c.entry_by)}` : null, timingText(c.timing)].filter(Boolean).join(' · ')}>
    Called {dayText(c.called_on)} · {c.status_text}{IN_TRADE.has(c.status) && c.return_pct != null ? ` ${c.return_pct > 0 ? '+' : ''}${c.return_pct}%` : ''}</span>)}</>;
}

const CALL_TONE: Record<Call['result'], 'positive' | 'negative' | 'info' | 'neutral'> = { right: 'positive', wrong: 'negative', open: 'info', no_trade: 'neutral' };
const CALL_FILTERS: { key: string; label: string; pick: (c: Call) => boolean }[] = [
  { key: 'open', label: 'Open', pick: (c) => ACTIVE_CALL.has(c.status) }, { key: 'waiting', label: 'Waiting for entry', pick: (c) => c.status === 'waiting' }, { key: 'in_trade', label: 'In trade', pick: (c) => IN_TRADE.has(c.status) },
  { key: 'right', label: 'Went right', pick: (c) => c.result === 'right' }, { key: 'wrong', label: 'Went wrong', pick: (c) => c.result === 'wrong' },
  { key: 'no_trade', label: 'No trade', pick: (c) => c.result === 'no_trade' }, { key: 'all', label: 'All', pick: () => true },
];

/** Every locked buy call of the last year, followed on the daily bars after it, so anyone can check whether our calls are going right. */
export function OurCalls({ tracked, onOpen }: { tracked: Tracked; onOpen: (c: Call) => void }) {
  const [filter, setFilter] = useState('open');
  const [query, setQuery] = useState('');
  const term = query.trim().toUpperCase();
  const pick = CALL_FILTERS.find((f) => f.key === filter)?.pick ?? (() => true);
  const shown = tracked.calls.filter((c) => pick(c) && (!term || (c.symbol ?? '').toUpperCase().includes(term) || (c.name ?? '').toUpperCase().includes(term)));
  const s = tracked.summary;
  const columns: Column<Call>[] = [
    { key: 'symbol', header: 'Stock', sticky: true, sortValue: (c) => c.symbol, render: (c) => <><strong>{c.symbol}</strong>{c.venue === 'BSE' && <small className="ui-muted"> BSE</small>}</> },
    { key: 'horizon', header: 'Horizon', sortValue: (c) => c.horizon, render: (c) => HORIZON_NAME[c.horizon] ?? c.horizon },
    { key: 'called', header: 'Called on', sortValue: (c) => c.called_on, firstSort: 'desc', render: (c) => <span>{dayText(c.called_on)} <small className="ui-muted">{VERDICT_TEXT[c.verdict] ?? c.verdict}</small></span> },
    { key: 'entry', header: 'Entry', align: 'right', sortValue: (c) => c.entry ?? null, render: (c) => <span title={c.filled_on ? `Filled on ${dayText(c.filled_on)}` : c.entry_by ? `Not filled yet; entry band ${inr(c.zone_low)} to ${inr(c.zone_high)} valid until ${dayText(c.entry_by)}` : 'Not filled'}>{inr(c.entry)}</span> },
    { key: 'stop', header: 'Stop', align: 'right', sortValue: (c) => c.stop_now ?? c.stop ?? null, render: (c) => <span title={c.status === 'book_profit' ? `Moved to the entry price after the first target (was ${inr(c.stop)})` : c.timing?.stop.sessions != null ? `Expected in about ${c.timing.stop.sessions} sessions (${c.timing.stop.chance_pct}% of similar moves)` : undefined}>{inr(c.stop_now ?? c.stop)}</span> },
    { key: 'target', header: 'Target', align: 'right', sortValue: (c) => c.target ?? null, render: (c) => <>{inr(c.target)}{c.part_book && c.target2 != null && <small className="ui-muted"> then {inr(c.target2)}</small>}</> },
    { key: 'expected', header: 'Expected by', sortValue: (c) => c.timing?.target.by ?? null, render: (c) => (c.timing?.target.by ? <span title={timingText(c.timing) ?? undefined}>{dayText(c.timing.target.by)} <small className="ui-muted">{c.timing.target.chance_pct}%</small></span> : '—') },
    { key: 'status', header: 'Status', sortValue: (c) => c.status_text, render: (c) => <Chip tone={CALL_TONE[c.result]} title={c.exit_on ? `Closed on ${dayText(c.exit_on)}` : c.booked_on ? `First target reached on ${dayText(c.booked_on)}` : undefined}>{c.status_text}</Chip> },
    { key: 'return', header: 'Return', align: 'right', firstSort: 'desc', sortValue: (c) => c.return_pct ?? null, render: (c) => (c.return_pct == null ? '—' : <span className={c.return_pct >= 0 ? 'rt-up' : 'rt-down'}>{c.return_pct > 0 ? '+' : ''}{c.return_pct}%</span>) },
    { key: 'note', header: 'Latest note', sortValue: (c) => c.notes?.at(-1)?.on ?? null, render: (c) => { const n = c.notes?.at(-1); return n ? <small title={n.text}>{dayText(n.on)}: {n.text}</small> : '—'; } },
  ];
  return <section className="rt-section" aria-label="Our calls">
    <div className="rt-section-head">
      <h3 className="rt-h">Our calls <b className="rt-count">{shown.length}</b> <small>{s && s.resolved > 0 ? `${s.right} of ${s.resolved} closed calls went right (${s.hit_rate_pct}%)` : 'every buy call, followed after it was made'}</small></h3>
      <div className="rt-v2-bar"><input type="search" placeholder="Search symbol or name" aria-label="Search our calls" value={query} onChange={(e) => setQuery(e.target.value)} />
        <select aria-label="Show calls" value={filter} onChange={(e) => setFilter(e.target.value)}>{CALL_FILTERS.map((f) => <option key={f.key} value={f.key}>{f.label}</option>)}</select></div>
    </div>
    {s?.by_horizon && <div className="rt-call-record" aria-label="Record by horizon">{HORIZONS.map((h) => { const r = s.by_horizon?.[h]; return r ? <div key={h}><b>{HORIZON_NAME[h]}</b><span>{r.closed ? `${r.right} of ${r.closed} right (${r.hit_rate_pct}%)` : 'no closed call yet'}</span><small>{r.avg_return_pct != null ? `average ${r.avg_return_pct > 0 ? '+' : ''}${r.avg_return_pct}% · ` : ''}{r.open} open</small></div> : null; })}</div>}
    {s?.rule && <p className="rt-note">{s.rule} Expected dates come from how long moves of the same size took in the stock&apos;s own history.</p>}
    <DataTable caption="Our calls" columns={columns} rows={shown} rowKey={(c) => `${c.instrument_id}-${c.horizon}-${c.called_on}`} onRowClick={onOpen} virtualiseAbove={100} empty={tracked.calls.length ? 'No call matches these filters.' : 'No buy call has been made yet.'} />
    {tracked.disclaimer && <p className="rt-note">{tracked.disclaimer}</p>}
  </section>;
}

const PAGE = 24;

/** One group of research tiles with its own search and sort. Tiles are added 24 at a time so the page stays quick to scroll. */
function CardSection({ title, hint, empty, rows, onOpen, waiting = false }: { title: string; hint: string; empty: string; rows: Row[]; onOpen: (row: Row) => void; waiting?: boolean }) {
  const [query, setQuery] = useState('');
  const [sort, setSort] = useState<'near' | 'score' | 'symbol'>(waiting ? 'near' : 'score');
  const [limit, setLimit] = useState(PAGE);
  const term = query.trim().toUpperCase();
  const found = rows.filter((r) => !term || r.symbol.toUpperCase().includes(term) || r.name.toUpperCase().includes(term));
  const sorted = sort === 'symbol' ? [...found].sort((a, b) => a.symbol.localeCompare(b.symbol))
    : sort === 'near' ? sortByDisplayedScore(found).sort((a, b) => { const x = entryFor(a).gap; const y = entryFor(b).gap; return x === y ? 0 : x - y; })
      : sortByDisplayedScore(found);
  return <section className="rt-section" aria-label={title}>
    <div className="rt-section-head">
      <h3 className="rt-h">{title} <b className="rt-count">{found.length}</b> <small>{hint}</small></h3>
      {rows.length > 1 && <div className="rt-v2-bar"><input type="search" placeholder="Search symbol or name" aria-label={`Search ${title}`} value={query} onChange={(e) => setQuery(e.target.value)} />
        <select aria-label={`Sort ${title}`} value={sort} onChange={(e) => setSort(e.target.value as 'near' | 'score' | 'symbol')}>{waiting && <option value="near">Closest to buy range</option>}<option value="score">Highest score</option><option value="symbol">Symbol A to Z</option></select></div>}
    </div>
    {found.length === 0 ? <p className="rt-note">{rows.length === 0 ? empty : 'No match for this search.'}</p>
      : <div className="rt-buy-grid">{sorted.slice(0, limit).map((r) => <LazyBuyCard key={r.instrument_id} row={r} onOpen={onOpen} waiting={waiting} />)}</div>}
    {sorted.length > limit && <button type="button" className="rt-btn rt-ghost rt-more" onClick={() => setLimit(limit + PAGE)}>Show more ({sorted.length - limit} remaining)</button>}
  </section>;
}

/** Daily research report: swing, positional and long-term only. Refreshes itself; new stocks appear without a reload. */
export function DailyReport({ onOpen }: { onOpen: (instrument: Instrument) => void }) {
  const [report, setReport] = useState<Report | null>(null);
  const [error, setError] = useState('');
  const [tab, setTab] = useState<Bucket | 'all' | 'calls'>('all');
  const load = useCallback(() => apiRequest<Report>('/research/daily-report').then((r) => { setReport(r); setError(''); }).catch(() => setError('The daily report could not be loaded. Retrying automatically.')), []);
  const researching = (report?.researching?.length ?? 0) > 0;
  useEffect(() => {
    void load();
    const timer = window.setInterval(() => void load(), researching ? POLL_FAST_MS : POLL_SLOW_MS);
    const onFocus = () => void load();
    window.addEventListener('focus', onFocus);
    return () => { window.clearInterval(timer); window.removeEventListener('focus', onFocus); };
  }, [load, researching]);
  const open = (row: Row) => onOpen({ id: row.instrument_id, symbol: row.symbol, display_name: row.name, venue: 'NSE', is_synthetic: false, card_researched_at: row.researched_at });
  const rows = useMemo(() => (report && tab !== 'calls' ? (tab === 'all' ? (Object.values(report.buckets).flat() as Row[]) : (report.buckets[tab] ?? [])) : []), [report, tab]);
  if (!report) return <section className="rt-card rt-daily" aria-label="Daily report">{error ? <p className="rt-alert rt-alert-error" role="alert">{error}</p> : <div className="rt-skel-block" aria-busy="true">Loading the daily report…</div>}</section>;
  const total = Object.values(report.counts).reduce((a, b) => a + b, 0);
  const candidates = [...report.buckets.buy, ...(report.buckets.setup_waiting ?? [])];     // split here, on the price each tile shows now
  const inRange = candidates.filter((r) => entryFor(r).inRange);
  const waiting = candidates.filter((r) => !entryFor(r).inRange);
  const counts: Partial<Record<Bucket, number>> = { ...report.counts, buy: inRange.length, setup_waiting: waiting.length };
  const others = rows.filter((r) => r.bucket !== 'buy' && r.bucket !== 'setup_waiting');
  const otherTitle = tab === 'all' ? 'Everything else' : STATUS_OF[tab as Bucket]?.label ?? 'Everything else';
  const tiles: { key: Bucket; label: string; hint: string }[] = [
    { key: 'buy', label: 'Buy now', hint: 'price inside the buy range' }, { key: 'setup_waiting', label: 'Wait for entry', hint: 'price outside the range' }, { key: 'in_trade', label: 'In trade', hint: 'our call is filled' }, { key: 'radar', label: 'Radar', hint: 'buy signal, no range yet' }, { key: 'hold', label: 'Hold', hint: 'in your portfolio' },
    { key: 'no_new_entry', label: 'No new entry', hint: 'not a buy now' }, { key: 'stale_data', label: 'Not current', hint: 'close or research is old' }, { key: 'not_enough_data', label: 'Needs data', hint: 'too little stored data' },
  ];
  return <section className="rt-daily" aria-label="Daily report">
    <div className="rt-daily-head">
      <div><h2>Today&apos;s research</h2><p className="rt-note">Swing, positional and long-term · {report.coverage?.universe_rule ?? `${total} stocks`} · updated {when(report.as_of)}</p></div>
      <span className={`rt-live${researching ? ' busy' : ''}`}>{researching ? `Researching ${report.researching?.join(', ')}…` : 'Auto-updating'}</span>
    </div>
    {error && <p className="rt-alert rt-alert-error" role="alert">{error}</p>}
    {report.coverage && <details className="rt-cover"><summary><b>Coverage</b> · {report.coverage.researched_current} of {report.coverage.universe} stocks researched and current{report.coverage.stale > 0 ? ` · ${report.coverage.stale} not current` : ''}{report.coverage.never_researched > 0 ? ` · ${report.coverage.never_researched} waiting` : ''} · last run {when(report.coverage.last_research_at)}</summary>
      <p className="rt-note"><b>Universe:</b> {report.coverage.universe_rule}</p><p className="rt-note"><b>Schedule:</b> {report.coverage.schedule}</p>
      <p className="rt-note">Every stock in the universe is listed below, including any that failed or are still waiting. Nothing is hidden.</p></details>}
    <div className="rt-tiles">{tiles.map((t) => <button key={t.key} type="button" className={`rt-tile rt-tile-${t.key}${tab === t.key ? ' active' : ''}`} onClick={() => setTab(tab === t.key ? 'all' : t.key)}><b>{counts[t.key] ?? 0}</b><span>{t.label}</span><small>{t.hint}</small></button>)}</div>
    <div className="rt-seg rt-seg-wide" role="tablist" aria-label="Filter">{TABS.map((t) => <button key={t.key} type="button" role="tab" aria-selected={tab === t.key} className={tab === t.key ? 'active' : ''} onClick={() => setTab(t.key)}>{t.label}</button>)}
      {report.tracked_calls && <button type="button" role="tab" aria-selected={tab === 'calls'} className={tab === 'calls' ? 'active' : ''} onClick={() => setTab('calls')}>Our calls</button>}</div>
    {tab === 'calls' && report.tracked_calls && <OurCalls tracked={report.tracked_calls} onOpen={(c) => onOpen({ id: c.instrument_id, symbol: c.symbol ?? '', display_name: c.name ?? c.symbol ?? '', venue: c.venue ?? 'NSE', is_synthetic: false, card_researched_at: null })} />}
    {total === 0 && <div className="rt-card rt-empty-state"><h3>Nothing to report yet</h3><p>Add a stock to a watchlist or record a holding. It is researched automatically and appears here within a minute or two.</p></div>}
    {total > 0 && (tab === 'all' || tab === 'buy') && <CardSection title="Buy now" hint="price is inside the buy range" empty="No stock is inside its buy range right now." rows={inRange} onOpen={open} />}
    {total > 0 && (tab === 'all' || tab === 'setup_waiting') && <CardSection title="Wait for entry" hint="a buy signal, but the price is outside the range" empty="No stock is waiting for an entry." rows={waiting} onOpen={open} waiting />}
    {total > 0 && tab !== 'buy' && tab !== 'setup_waiting' && tab !== 'calls' && <OtherStocks key={tab} title={otherTitle} rows={others} onOpen={open} />}
    <p className="rt-disclaimer">{report.disclaimer}</p>
  </section>;
}

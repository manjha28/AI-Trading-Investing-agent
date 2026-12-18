import { useCallback, useState } from 'react';

export type Check = { key: string; label: string; pass: boolean | null };
export type Level = { price: string; kind: string };
export type Zone = {
  direction: 'bullish' | 'bearish'; lo: string; hi: string; status: 'fresh' | 'tested' | 'mitigated';
  zone_index: number; impulse_index: number; touch_index: number | null; zone_time: string; impulse_time: string; touch_time: string | null;
  age_candles: number; distance_pct: number | null; distance_atr?: number | null; inside: boolean; invalidation: string; atr: string | null; impulse_range: string | null;
  range_x_atr: number | null; break_level: string | null; volume_x: number | null;
  checks?: Check[]; passed?: number; next_level?: Level | null; reward_risk?: number | null;
  tradeable?: boolean; tradeable_reasons?: string[]; adtv_crore?: number | null;
};
export type Profile = { low: string; high: string; step: string; up: number[]; down: number[]; poc: number; poc_price: string; method: string; hvn?: number[]; lvn?: number[] };
export type Delivery = { pct: string; day: string; current: boolean; prior_avg: string | null; prior_n: number };
export type OpenInterest = { oi: number; day: string; current: boolean; change_pct: number | null; note: string | null };
export type Depth = { bid: string | null; bid_qty: number | null; ask: string | null; ask_qty: number | null; total_buy_qty: number | null; total_sell_qty: number | null;
  buy_share: number | null; spread_pct: number | null; captured_at: string; current: boolean; levels?: BookLevel[] | null; source?: string };
/** One of the five best book levels from the live feed, best first. A side with no order is null. */
export type BookLevel = { bid: string | null; bid_qty: number | null; bid_orders: number | null; ask: string | null; ask_qty: number | null; ask_orders: number | null };
/** The once-a-second refresh of one stock's book and last price. */
export type Book = { symbol: string; depth: Depth | null; live: Live | null };
export type Live = { last_price: string | null; last_trade_at: string; day_open: string | null; day_high: string | null; day_low: string | null; day_volume: number | null; received_at: string; current: boolean };
export type Context = { delivery: Delivery | null; oi: OpenInterest | null; depth?: Depth | null; live?: Live | null };
/** The price to show: the live feed's last traded price while it is current, otherwise the last completed 1-minute candle's close. */
export const shownPrice = (c: { last: string; context?: Context | null }): string => (c.context?.live?.current && c.context.live.last_price ? c.context.live.last_price : c.last);
export type Card = { symbol: string; instrument_id: string; name: string; sector: string | null; fno: boolean; held: boolean; last: string; change_pct: number | null; day_change_pct?: number | null; prev_close?: string | null; vwap: string | null; zone: Zone; profile: Profile | null; context?: Context | null;
  buy_share?: number | null; vwap_gap_pct?: number | null; flow_strength?: number | null };
export type Feed = 'live' | 'behind' | 'closed' | 'none';
/** The newest live candle pass: when it ran, stocks stored and failed, and the commonest failure. */
export type Fetch = { at: string; stored: number; failed: number; skipped: number; reason: string | null };
export type State = { feed: Feed; session_date: string | null; market_open: boolean; note: string; fetch?: Fetch | null };
export type Universe = 'all' | 'fno' | 'held';
export type SectorRow = { sector: string; avg_pct: number | null; median_pct?: number | null; share_up: number; n: number };
export type Pulse = { up: number; down: number; total: number; sectors: SectorRow[]; flat?: number; flat_pct?: number; histogram?: { pct: number; n: number }[]; leading: SectorRow | null; lagging: SectorRow | null; points: { symbol: string; pct: number }[] };
export type Params = { impulse_atr: number; atr_len: number; break_bars: number; back_bars: number; volume_x: number; profile_bins: number; max_distance_pct: number; thin_zero_share: number; stale_minutes: number; candle: string; ranking_rule?: string };
export type Hidden = { symbol: string; reason: string; detail: string };
export type StrengthRow = {
  symbol: string; instrument_id: string; sector: string | null; fno: boolean;
  change_pct: number; daily_atr_pct: number | null; strength: number | null; adtv_crore: number | null; has_live_zone: boolean;
};
export type StrengthSector = { sector: string; avg_strength: number | null; n: number };
export type StrengthBoard = {
  bullish: StrengthRow[]; bearish: StrengthRow[]; unscored: number;
  sectors_bullish: StrengthSector[]; sectors_bearish: StrengthSector[]; methodology: string;
};
export type Board = {
  label: string; state: State; built_at: string; params: Params;
  universe: { selected: Universe; counts: Record<Universe, number>; held_total: number; note: string };
  pulse: Pulse; strength_board: StrengthBoard; bullish: Card[]; bullish_total: number; bullish_untradeable_hidden: number; bullish_offset: number;
  bearish: Card[]; bearish_total: number; bearish_untradeable_hidden: number; bearish_offset: number; show_untradeable: boolean;
  grid: string[]; paths: { symbol: string; p: (number | null)[] }[];
  hidden: { total: number; by_reason: Record<string, number>; examples: Hidden[] };
  coverage: { stocks_shown: number; stocks_hidden: number; sector_known_share: number | null; volume_note: string; delivery_latest: string | null; oi_latest: string | null; depth_latest?: string | null; live_latest?: string | null };
};
export type Tf = '5m' | '15m' | '1h' | '1d';
export type BuildUp = 'LB' | 'SC' | 'SB' | 'LU';
export type Bar = { t: string; o: string; h: string; l: string; c: string; v: number };
export type ChartData = {
  label?: string; symbol: string; tf: Tf; candles: Bar[]; forming?: (Omit<Bar, 'v'> & { v: number | null }) | null; vwap: (string | null)[]; anchored_vwap: (string | null)[]; anchor: { index: number; rule: string } | null;
  build_up: (BuildUp | null)[]; build_up_note: string | null; source?: string; note?: string;
};
export type Strike = { strike: string; call_oi: number | null; put_oi: number | null; call_prev_oi: number | null; put_prev_oi: number | null };
export type OptionWalls = {
  available: true; expiry: string; captured_at: string; age_minutes: number; stale: boolean; underlying_price: string | null; step: string | null; strikes: Strike[];
  call_wall: string | null; put_wall: string | null; call_wall_2: string | null; put_wall_2: string | null; max_pain: string | null; pcr: number | null; method?: string;
} | { available: false; note: string };
export type Spoke = { key: string; label: string; value: number | null; component: number | null; reason: string };
export type Signals = {
  label: string; symbol: string; options: OptionWalls; spokes: Spoke[]; score: number | null; score_known: number; conviction: number | null;
  range: { lo: string; hi: string; sessions: number; daily_atr: string; to: string | null } | null; method: string;
};
export const BUILD_UP_LABEL: Record<BuildUp, string> = { LB: 'Long build-up', SC: 'Short covering', SB: 'Short build-up', LU: 'Long unwinding' };
/** Build-up from the day's price change and OI change (both must be known): price up + OI up = long build-up, and so on. */
export function buildUpOf(pricePct: number | null | undefined, oiPct: number | null | undefined): BuildUp | null {
  if (pricePct === null || pricePct === undefined || oiPct === null || oiPct === undefined) return null;
  return pricePct >= 0 ? (oiPct >= 0 ? 'LB' : 'SC') : (oiPct >= 0 ? 'SB' : 'LU');
}
export const reducedMotion = () => typeof window !== 'undefined' && typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
/** A CSS custom property's value from the page, for canvas drawing (the canvas cannot read var()). */
export const cssVar = (name: string, el?: Element | null) => (typeof window === 'undefined' ? '' : getComputedStyle(el ?? document.documentElement).getPropertyValue(name).trim());
export type Candle = { t: string; o: string; h: string; l: string; c: string; v: number };
export type Detail = {
  label: string; state: State; params: Params; symbol: string; instrument_id?: string; name: string; sector: string | null; fno: boolean; held: boolean;
  last: string; day_open: string; change_pct: number | null; day_change_pct?: number | null; prev_close?: string | null; vwap_last: string | null; live_zones: Partial<Record<'bullish' | 'bearish', Zone>>;
  context?: Context; session_date: string; candles: Candle[]; vwap: (string | null)[]; zones: Zone[]; levels: { resistance: Level[]; support: Level[] }; profile: Profile | null; zero_volume_share: number | null;
};

/** Indian digit grouping applied to a decimal STRING (never through a float): "1234567.5" -> "12,34,567.5". */
export function groupIN(value: string | null | undefined): string {
  if (value === null || value === undefined || value === '') return '—';
  const [int, frac] = value.split('.');
  const neg = int.startsWith('-');
  const digits = neg ? int.slice(1) : int;
  const head = digits.length > 3 ? digits.slice(0, -3).replace(/\B(?=(\d{2})+(?!\d))/g, ',') + ',' + digits.slice(-3) : digits;
  return (neg ? '-' : '') + head + (frac !== undefined ? '.' + frac : '');
}
export const signed = (x: number | null | undefined, places = 2) => (x === null || x === undefined ? '—' : `${x >= 0 ? '+' : ''}${x.toFixed(places)}%`);
export const istTime = (iso: string) => new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'Asia/Kolkata' }).format(new Date(iso));
export const num = (s: string | null | undefined) => (s === null || s === undefined ? NaN : Number(s));        // geometry only: positions on a chart, never a displayed money figure

const dayLabel = (d: string) => new Intl.DateTimeFormat('en-GB', { day: '2-digit', month: 'short', timeZone: 'UTC' }).format(new Date(`${d}T00:00:00Z`));
/** Delivery % as text: "72.3%" for the board session, "72.3% (01 Dec)" when it is an older session's figure, "—" when none is stored. */
export const deliveryText = (d: Delivery | null | undefined) => (d ? `${d.pct}%${d.current ? '' : ` (${dayLabel(d.day)})`}` : '—');
export const deliveryVsAvg = (d: Delivery | null | undefined) => (d && d.current && d.prior_avg ? `${d.pct}% (avg ${d.prior_avg}%)` : null);
/** Open interest in lakh/crore contracts-count terms is NOT converted; shown as the stored contract count with Indian grouping. */
export const oiText = (o: OpenInterest | null | undefined) => (o ? `${groupIN(String(o.oi))}${o.change_pct === null ? '' : ` (${signed(o.change_pct, 1)})`}${o.current ? '' : ` · ${dayLabel(o.day)}`}` : '—');

export const OI_MAX_AGE_DAYS = 3;
/** Whole days between the stored OI day and the board session. Unknown (no OI, no session) is null, never zero. */
export function oiAgeDays(o: OpenInterest | null | undefined, session: string | null | undefined): number | null {
  if (!o || !session) return null;
  return Math.round((Date.parse(`${session}T00:00:00Z`) - Date.parse(`${o.day}T00:00:00Z`)) / 86_400_000);
}
/** OI is shown only when it is at most three days older than the board session; older figures would read as current positioning. */
export const oiUsable = (o: OpenInterest | null | undefined, session: string | null | undefined) => { const a = oiAgeDays(o, session); return a !== null && a <= OI_MAX_AGE_DAYS; };

/** One real text size for every SVG on the zone board: an SVG scales with its box, so a fixed font-size in its own units shows at a different size on each chart.
 * Returns a ref for the <svg> and a style that sets --svg-fs to PX real pixels (PX x viewBox width / drawn width). */
export function useSvgFont(viewW: number, px = 12) {
  const [fs, setFs] = useState(px);
  const ref = useCallback((el: SVGSVGElement | null) => {
    if (!el || typeof ResizeObserver === 'undefined') return undefined;
    const ro = new ResizeObserver(() => { const w = el.getBoundingClientRect().width; if (w > 0) setFs(Math.round(((px * viewW) / w) * 100) / 100); });
    ro.observe(el);
    return () => ro.disconnect();
  }, [viewW, px]);
  return { ref, style: { '--svg-fs': `${fs}px` } as React.CSSProperties };
}

/** Why the board is behind, from the newest candle pass, so a failing fetch shows on the page and not only in the server log. */
export function fetchLine(f: Fetch | null | undefined): string {
  if (!f) return 'No candle fetch has run since the last restart.';
  const at = new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'Asia/Kolkata' }).format(new Date(f.at));
  const parts: string[] = [];
  if (f.stored || f.failed) parts.push(`${f.stored} ${f.stored === 1 ? 'stock' : 'stocks'} updated, ${f.failed} failed`);
  if (f.reason) parts.push(f.stored || f.failed ? `commonest failure: ${f.reason}` : f.reason);
  return `Last candle fetch ${at} IST: ${parts.length ? parts.join('; ') : 'nothing fetched'}.`;
}

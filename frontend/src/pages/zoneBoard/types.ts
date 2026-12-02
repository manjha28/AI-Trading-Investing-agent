export type Check = { key: string; label: string; pass: boolean | null };
export type Level = { price: string; kind: string };
export type Zone = {
  direction: 'bullish' | 'bearish'; lo: string; hi: string; status: 'fresh' | 'tested' | 'mitigated';
  zone_index: number; impulse_index: number; touch_index: number | null; zone_time: string; impulse_time: string; touch_time: string | null;
  age_candles: number; distance_pct: number | null; inside: boolean; invalidation: string; atr: string | null; impulse_range: string | null;
  range_x_atr: number | null; break_level: string | null; volume_x: number | null;
  checks?: Check[]; passed?: number; next_level?: Level | null; reward_risk?: number | null;
};
export type Profile = { low: string; high: string; step: string; up: number[]; down: number[]; poc: number; poc_price: string; method: string };
export type Card = { symbol: string; name: string; sector: string | null; fno: boolean; held: boolean; last: string; change_pct: number | null; vwap: string | null; zone: Zone; profile: Profile | null };
export type Feed = 'live' | 'behind' | 'closed' | 'none';
export type State = { feed: Feed; session_date: string | null; market_open: boolean; note: string };
export type Universe = 'all' | 'fno' | 'held';
export type SectorRow = { sector: string; avg_pct: number | null; share_up: number; n: number };
export type Pulse = { up: number; down: number; total: number; sectors: SectorRow[]; leading: SectorRow | null; lagging: SectorRow | null; points: { symbol: string; pct: number }[] };
export type Params = { impulse_atr: number; atr_len: number; break_bars: number; back_bars: number; volume_x: number; profile_bins: number; max_distance_pct: number; thin_zero_share: number; stale_minutes: number; candle: string };
export type Hidden = { symbol: string; reason: string; detail: string };
export type Board = {
  label: string; state: State; built_at: string; params: Params;
  universe: { selected: Universe; counts: Record<Universe, number>; note: string };
  pulse: Pulse; bullish: Card[]; bullish_total: number; bearish: Card[]; bearish_total: number;
  grid: string[]; paths: { symbol: string; p: (number | null)[] }[];
  hidden: { total: number; by_reason: Record<string, number>; examples: Hidden[] };
  coverage: { stocks_shown: number; stocks_hidden: number; sector_known_share: number | null; volume_note: string };
};
export type Candle = { t: string; o: string; h: string; l: string; c: string; v: number };
export type Detail = {
  label: string; state: State; params: Params; symbol: string; name: string; sector: string | null; fno: boolean; held: boolean;
  last: string; day_open: string; change_pct: number | null; vwap_last: string | null; live_zones: Partial<Record<'bullish' | 'bearish', Zone>>;
  session_date: string; candles: Candle[]; vwap: (string | null)[]; zones: Zone[]; levels: { resistance: Level[]; support: Level[] }; profile: Profile | null; zero_volume_share: number | null;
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

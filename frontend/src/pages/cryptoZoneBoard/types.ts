export const num = (s: string | null | undefined): number => (s == null ? NaN : Number(s));
export const groupIN = (s: string | null | undefined): string => (s == null ? '--' : Number(s).toLocaleString('en-US', { maximumFractionDigits: 6 }));
export const utcTime = (iso: string): string => new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'UTC' }).format(new Date(iso));

export type Check = { key: string; label: string; pass: boolean | null };
export type Level = { price: string; kind: string };
export type Zone = {
  direction: 'bullish' | 'bearish'; lo: string; hi: string; status: string;
  zone_index: number; impulse_index: number; touch_index?: number | null;
  impulse_time: string; zone_time: string; distance_pct: number | null; distance_atr: number | null; invalidation: string;
  atr: string | null; range_x_atr: number | null; volume_x: number | null; break_level?: string | null;
  checks?: Check[]; passed?: number; next_level?: Level | null; reward_risk?: number | null;
  tradeable?: boolean; tradeable_reasons?: string[];
};
export type Candle = { t: string; o: string; h: string; l: string; c: string; v: number };
export type Card = {
  symbol: string; last: string; vwap: string | null; turnover_usd: string; spread_bps: string; funding_rate: string | null;
  change_24h_pct: number | null; zones: Record<string, Zone>;
};
export type FlowCard = { symbol: string; change_24h_pct: number | null; path: { t: string; pct: number | null }[] };
export type Params = { impulse_atr: number; atr_len: number; break_bars: number; back_bars: number; max_distance_pct: number; min_turnover_usd: number; round_trip_cost_pct: number };
export type Board = {
  label: string; built_at: string; universe_size: number; resolution: string; lookback_days: number; params: Params;
  ranking_rule: string; show_untradeable: boolean;
  bullish: Card[]; bullish_total: number; bullish_untradeable_hidden: number;
  bearish: Card[]; bearish_total: number; bearish_untradeable_hidden: number;
  leaders: FlowCard[]; laggards: FlowCard[];
  coverage: { universe_size: number; shown: number; skipped: number };
  skipped: { symbol: string; reason: string; detail: string }[];
};
export type Detail = {
  label: string; found: boolean; symbol: string; last?: string; vwap?: string | null; change_24h_pct?: number | null;
  zones?: Record<string, Zone>; candles?: Candle[]; vwap_series?: (string | null)[];
  levels?: { resistance: Level[]; support: Level[] };
};

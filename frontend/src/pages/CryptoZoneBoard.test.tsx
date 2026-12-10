import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { CryptoZoneBoardPage } from './CryptoZoneBoard';
import type { Board, Card, Detail, Zone } from './cryptoZoneBoard/types';

const mockApi = vi.hoisted(() => vi.fn());
vi.mock('../api', () => ({ apiRequest: mockApi }));
afterEach(() => { cleanup(); mockApi.mockReset(); });

// TEST DATA ONLY: hand-made API payloads. Nothing here is market data.
const zone = (direction: 'bullish' | 'bearish', o: Partial<Zone> = {}): Zone => ({
  direction, lo: '99.00', hi: '100.00', status: 'fresh', zone_index: 3, impulse_index: 4,
  impulse_time: '2026-12-09T04:05:00+00:00', zone_time: '2026-12-09T04:00:00+00:00', distance_pct: 0.4, distance_atr: 0.5,
  invalidation: '99.00', atr: '0.80', range_x_atr: 5.4, volume_x: 3,
  checks: [{ key: 'impulse', label: 'Impulse range is at least 1.8 x ATR(14)', pass: true }], passed: 3,
  next_level: { price: '104.00', kind: 'swing high' }, reward_risk: 2.5, tradeable: true, tradeable_reasons: [], ...o,
});
const card = (symbol: string, direction: 'bullish' | 'bearish', o: Partial<Card> = {}): Card => ({
  symbol, last: '101.50', vwap: '100.80', turnover_usd: '5000000', spread_bps: '3', funding_rate: '0.01%',
  change_24h_pct: 1.25, zones: { [direction]: zone(direction) }, ...o,
});
const path24h = (pct: number) => Array.from({ length: 10 }, (_, i) => ({
  t: new Date(Date.now() - (9 - i) * 2 * 3_600_000).toISOString(), pct: (pct * (i + 1)) / 10,
}));
const board = (o: Partial<Board> = {}): Board => ({
  label: 'Decision support, not investment advice. Zones are context, not signals or orders.',
  built_at: '2026-12-09T10:00:00+00:00', universe_size: 20, resolution: '5m', lookback_days: 3,
  params: { impulse_atr: 1.8, atr_len: 14, break_bars: 5, back_bars: 5, max_distance_pct: 4, min_turnover_usd: 2000000, round_trip_cost_pct: 0.118 },
  ranking_rule: 'Ranked by: checks, then closeness, then liquidity', show_untradeable: false,
  bullish: [card('BTCUSD', 'bullish')], bullish_total: 1, bullish_untradeable_hidden: 0,
  bearish: [card('ETHUSD', 'bearish')], bearish_total: 1, bearish_untradeable_hidden: 0,
  leaders: [{ symbol: 'BTCUSD', change_24h_pct: 6.2, path: path24h(6.2) }, { symbol: 'SOLUSD', change_24h_pct: 3.1, path: path24h(3.1) }],
  laggards: [{ symbol: 'ETHUSD', change_24h_pct: -4.4, path: path24h(-4.4) }],
  coverage: { universe_size: 20, shown: 15, skipped: 5 }, skipped: [], ...o,
});
const detail = (symbol: string, direction: 'bullish' | 'bearish'): Detail => ({
  label: 'x', found: true, symbol, last: '101.50', vwap: '100.80', change_24h_pct: 1.25,
  zones: { [direction]: zone(direction) },
  candles: Array.from({ length: 30 }, (_, i) => ({ t: `2026-12-09T0${3 + Math.floor((45 + 5 * i) / 60)}:${String((45 + 5 * i) % 60).padStart(2, '0')}:00+00:00`, o: '100.00', h: '101.00', l: '99.50', c: i % 2 ? '100.40' : '100.10', v: 1000 })),
  vwap_series: Array(30).fill('100.20'), levels: { resistance: [{ price: '104.00', kind: 'swing high' }], support: [{ price: '98.50', kind: 'swing low' }] },
});
const route = (b: Board) => (path: string) => {
  if (path.startsWith('/crypto-zone-board/coins/')) {
    const sym = decodeURIComponent(path.split('/').pop() as string);
    return Promise.resolve(detail(sym, sym === 'ETHUSD' ? 'bearish' : 'bullish'));
  }
  return Promise.resolve(b);
};

describe('CryptoZoneBoardPage', () => {
  it('shows the board and the plain, low-key disclaimer (not alarming language)', async () => {
    mockApi.mockImplementation(route(board()));
    render(<CryptoZoneBoardPage />);
    await waitFor(() => expect(screen.getByText(/Decision support, not investment advice/)).toBeTruthy());
    expect(screen.getByRole('region', { name: 'Bullish zones' })).toBeTruthy();
    expect(screen.getByRole('region', { name: 'Bearish zones' })).toBeTruthy();
  });

  it('shows the crypto-native 24h pulse with leader/laggard headlines, not the old flat flow strip', async () => {
    mockApi.mockImplementation(route(board()));
    render(<CryptoZoneBoardPage />);
    const pulse = await screen.findByRole('region', { name: '24h pulse' });
    expect(within(pulse).getByText('Top leader')).toBeTruthy();
    expect(within(pulse).getByText(/^BTCUSD \+6\.20%$/, { selector: 'div' })).toBeTruthy();
    expect(within(pulse).getByText('Top laggard')).toBeTruthy();
    expect(within(pulse).getByText(/^ETHUSD -4\.40%$/, { selector: 'div' })).toBeTruthy();
    expect(within(pulse).getByRole('button', { name: 'Dots' })).toBeTruthy();
    expect(within(pulse).getByRole('button', { name: 'Flow replay' })).toBeTruthy();
  });

  it('a dot in the 24h pulse can be selected to read its exact change', async () => {
    mockApi.mockImplementation(route(board()));
    render(<CryptoZoneBoardPage />);
    const pulse = await screen.findByRole('region', { name: '24h pulse' });
    fireEvent.click(within(pulse).getByRole('button', { name: /^SOLUSD \+3\.10%/ }));
    expect(within(pulse).getByText(/^SOLUSD\s+\+3\.10% · 24h/, { selector: 'text' })).toBeTruthy();
  });

  it('switching to Flow replay shows the rolling-24h UTC replay controls, not a session grid', async () => {
    mockApi.mockImplementation(route(board()));
    render(<CryptoZoneBoardPage />);
    const pulse = await screen.findByRole('region', { name: '24h pulse' });
    fireEvent.click(within(pulse).getByRole('button', { name: 'Flow replay' }));
    expect(within(pulse).getByRole('button', { name: /Play replay/ })).toBeTruthy();
    expect(within(pulse).getByText(/Replay to .* UTC/)).toBeTruthy();
    expect(within(pulse).getByText(/rolling change vs its own price 24 hours before/)).toBeTruthy();
  });

  it('picking a coin loads its detail chart', async () => {
    mockApi.mockImplementation(route(board()));
    render(<CryptoZoneBoardPage />);
    await waitFor(() => expect(screen.getByRole('region', { name: 'Bullish zones' })).toBeTruthy());
    await waitFor(() => expect(screen.getByRole('region', { name: 'BTCUSD zone chart' })).toBeTruthy());
    const bearish = screen.getByRole('region', { name: 'Bearish zones' });
    fireEvent.click(within(bearish).getByRole('button', { name: /ETHUSD/ }));
    await waitFor(() => expect(screen.getByRole('region', { name: 'ETHUSD zone chart' })).toBeTruthy());
  });

  it('the pulse does not render when there are no leaders or laggards', async () => {
    mockApi.mockImplementation(route(board({ leaders: [], laggards: [] })));
    render(<CryptoZoneBoardPage />);
    await waitFor(() => expect(screen.getByRole('region', { name: 'Bullish zones' })).toBeTruthy());
    expect(screen.queryByRole('region', { name: '24h pulse' })).toBeNull();
  });
});

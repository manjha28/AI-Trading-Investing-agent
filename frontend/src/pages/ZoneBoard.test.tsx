import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ZoneBoardPage } from './ZoneBoard';
import { groupIN } from './zoneBoard/types';
import type { Board, Card, Detail, Zone } from './zoneBoard/types';

const mockApi = vi.hoisted(() => vi.fn());
vi.mock('../api', () => ({ apiRequest: mockApi }));
afterEach(() => { cleanup(); mockApi.mockReset(); });

// TEST DATA ONLY: hand-made API payloads. Nothing here is market data.
const zone = (direction: 'bullish' | 'bearish', o: Partial<Zone> = {}): Zone => ({
  direction, lo: '99.00', hi: '100.00', status: 'fresh', zone_index: 3, impulse_index: 4, touch_index: null, zone_time: '2026-12-02T04:00:00+00:00', impulse_time: '2026-12-02T04:05:00+00:00', touch_time: null,
  age_candles: 6, distance_pct: 0.4, inside: false, invalidation: '99.00', atr: '0.80', impulse_range: '4.30', range_x_atr: 5.4, break_level: '100.60', volume_x: 3,
  checks: [{ key: 'impulse', label: 'Impulse range is at least 1.8 x ATR(14)', pass: true }, { key: 'at_poc', label: 'Zone sits within one price bin of the volume point of control', pass: null }], passed: 3, next_level: { price: '104.00', kind: 'swing high' }, reward_risk: 2.5, ...o,
});
const profile = { low: '98.00', high: '104.00', step: '0.23', up: [5, 9, 3, 1], down: [2, 4, 1, 0], poc: 1, poc_price: '99.00', method: 'approximation' };
const card = (symbol: string, direction: 'bullish' | 'bearish', o: Partial<Card> = {}): Card => ({ symbol, name: `${symbol} Ltd`, sector: 'Industrials', fno: false, held: false, last: '101.50', change_pct: 1.25, vwap: '100.80', zone: zone(direction), profile, ...o });
const board = (o: Partial<Board> = {}): Board => ({
  label: 'Decision support, not investment advice.', built_at: '2026-12-02T10:00:00+00:00', state: { feed: 'closed', session_date: '2026-12-02', market_open: false, note: 'Market closed. Zones are from the 02 Dec 2026 session.' },
  params: { impulse_atr: 1.8, atr_len: 14, break_bars: 5, back_bars: 5, volume_x: 1.5, profile_bins: 26, max_distance_pct: 3, thin_zero_share: 0.2, stale_minutes: 10, candle: '5m' },
  universe: { selected: 'all', counts: { all: 3, fno: 1, held: 1 }, note: 'Tracked NSE equities with stored 1-minute bars; this is not an index constituent list.' },
  pulse: { up: 2, down: 1, total: 3, sectors: [{ sector: 'Industrials', avg_pct: 0.5, share_up: 0.66, n: 3 }], leading: { sector: 'Industrials', avg_pct: 0.5, share_up: 0.66, n: 3 }, lagging: null, points: [{ symbol: 'AAA', pct: 1.2 }, { symbol: 'BBB', pct: -0.8 }] },
  bullish: [card('AAA', 'bullish', { held: true }), card('CCC', 'bullish')], bullish_total: 2, bearish: [card('BBB', 'bearish', { change_pct: -0.8 })], bearish_total: 1,
  grid: Array.from({ length: 75 }, (_, i) => `${String(Math.floor((555 + 5 * i) / 60)).padStart(2, '0')}:${String((555 + 5 * i) % 60).padStart(2, '0')}`),
  paths: [{ symbol: 'AAA', p: [0, 0.4, 1.2, ...Array(72).fill(null)] }, { symbol: 'BBB', p: [0, -0.3, -0.8, ...Array(72).fill(null)] }],
  hidden: { total: 2, by_reason: { behind: 1, thin_volume: 1 }, examples: [{ symbol: 'OLDCO', reason: 'behind', detail: 'Newest bars are from 01 Dec 2026, not 02 Dec 2026.' }, { symbol: 'THINCO', reason: 'thin_volume', detail: '40% of this session\'s 5-minute candles have no volume (limit 20%).' }] },
  coverage: { stocks_shown: 3, stocks_hidden: 2, sector_known_share: 0.6, volume_note: 'Volume at price is built from 1-minute bars (an approximation).' }, ...o,
});
const detail = (symbol: string, direction: 'bullish' | 'bearish'): Detail => ({
  label: 'x', state: board().state, params: board().params, symbol, name: `${symbol} Ltd`, sector: 'Industrials', fno: false, held: symbol === 'AAA', last: '101.50', day_open: '99.50', change_pct: 1.25, vwap_last: '100.80',
  live_zones: { [direction]: zone(direction) }, session_date: '2026-12-02',
  candles: Array.from({ length: 12 }, (_, i) => ({ t: `2026-12-02T0${3 + Math.floor((45 + 5 * i) / 60)}:${String((45 + 5 * i) % 60).padStart(2, '0')}:00+00:00`, o: '100.00', h: '101.00', l: '99.50', c: i % 2 ? '100.40' : '100.10', v: 1000 })),
  vwap: Array(12).fill('100.20'), zones: [zone(direction)], levels: { resistance: [{ price: '104.00', kind: 'swing high' }], support: [{ price: '98.50', kind: 'swing low' }] }, profile, zero_volume_share: 0,
});
const route = (b: Board) => (path: string) => {
  if (path.startsWith('/zone-board/stocks/')) {
    const sym = decodeURIComponent(path.split('/').pop() as string);
    return Promise.resolve(detail(sym, sym === 'BBB' ? 'bearish' : 'bullish'));
  }
  return Promise.resolve(b);
};

describe('groupIN', () => {
  it('groups digits the Indian way from the decimal string, never through a float', () => {
    expect(groupIN('1234567.50')).toBe('12,34,567.50');
    expect(groupIN('999.00')).toBe('999.00');
    expect(groupIN('1000.05')).toBe('1,000.05');
    expect(groupIN('0.10')).toBe('0.10');
    expect(groupIN(null)).toBe('—');
  });
});

describe('ZoneBoardPage', () => {
  it('shows the board, the feed state, the labels, and loads the first stock into the chart with its derivation', async () => {
    mockApi.mockImplementation(route(board()));
    render(<ZoneBoardPage />);
    await waitFor(() => expect(screen.getByText(/Zones are from the 02 Dec 2026 session/)).toBeTruthy());
    expect(screen.getByText(/Decision support, not investment advice/)).toBeTruthy();
    expect(screen.getByText(/Unvalidated: no measured hit rate yet/)).toBeTruthy();
    expect(screen.getByRole('region', { name: 'Bullish zones' })).toBeTruthy();
    expect(screen.getByRole('region', { name: 'Bearish zones' })).toBeTruthy();
    await waitFor(() => expect(screen.getByRole('region', { name: 'AAA zone chart' })).toBeTruthy());
    const d = screen.getByRole('region', { name: 'AAA zone chart' });
    expect(within(d).getByText('How this zone was computed')).toBeTruthy();
    expect(within(d).getByText(/You hold this stock/)).toBeTruthy();
    expect(within(d).getByText('1 : 2.5')).toBeTruthy();
    expect(within(d).getByText(/volume point of control \(unknown: not enough data\)/)).toBeTruthy();          // an unknown check says unknown, not failed
    expect(within(d).getByText(/no entry, stop or target is drawn/)).toBeTruthy();
  });

  it('picking another card loads that stock; a bearish pick draws the bearish chart', async () => {
    mockApi.mockImplementation(route(board()));
    render(<ZoneBoardPage />);
    await waitFor(() => expect(screen.getByRole('region', { name: 'AAA zone chart' })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: /^BBB, bearish zone/ }));
    await waitFor(() => expect(screen.getByRole('region', { name: 'BBB zone chart' })).toBeTruthy());
    expect(within(screen.getByRole('region', { name: 'BBB zone chart' })).getByText('WATCH · BEARISH #1')).toBeTruthy();
    expect(mockApi).toHaveBeenCalledWith('/zone-board/stocks/BBB');
  });

  it('changing the universe asks the API for that universe', async () => {
    mockApi.mockImplementation(route(board()));
    render(<ZoneBoardPage />);
    await waitFor(() => expect(screen.getByRole('region', { name: 'Bullish zones' })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: /^F&O/ }));
    await waitFor(() => expect(mockApi).toHaveBeenCalledWith('/zone-board?universe=fno'));
  });

  it('says plainly when the feed is behind, and lists what the data checks hid and why', async () => {
    mockApi.mockImplementation(route(board({ state: { feed: 'behind', session_date: '2026-12-01', market_open: true, note: 'The market is open but the newest stored bars are from 01 Dec 2026. The intraday feed is not connected, so these zones are from that session and are not live.' } })));
    render(<ZoneBoardPage />);
    await waitFor(() => expect(screen.getByText(/The intraday feed is not connected/)).toBeTruthy());
    expect(screen.getByText('Feed behind', { exact: false })).toBeTruthy();
    const hidden = screen.getByRole('region', { name: 'Hidden by data checks' });
    expect(within(hidden).getByText('OLDCO')).toBeTruthy();
    expect(within(hidden).getByText(/Newest bars are from 01 Dec 2026/)).toBeTruthy();
    expect(within(hidden).getByText('THINCO')).toBeTruthy();
  });

  it('shows nothing invented when there are no stored bars, and surfaces an API error', async () => {
    mockApi.mockImplementation(route(board({ state: { feed: 'none', session_date: null, market_open: false, note: 'No stored 1-minute bars.' }, bullish: [], bearish: [], bullish_total: 0, bearish_total: 0 })));
    render(<ZoneBoardPage />);
    await waitFor(() => expect(screen.getByText(/nothing to show. Nothing is estimated/)).toBeTruthy());
    cleanup();
    mockApi.mockReset();
    mockApi.mockRejectedValue(new Error('Verify your email address first.'));
    render(<ZoneBoardPage />);
    await waitFor(() => expect(screen.getByRole('alert').textContent).toMatch(/Verify your email address first/));
  });

  it('an empty column says so instead of showing filler', async () => {
    mockApi.mockImplementation(route(board({ bearish: [], bearish_total: 0 })));
    render(<ZoneBoardPage />);
    await waitFor(() => expect(screen.getByText(/No fresh or tested bearish zone within the distance limit/)).toBeTruthy());
  });
});

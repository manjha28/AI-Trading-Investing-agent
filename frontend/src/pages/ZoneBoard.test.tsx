import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ZoneBoardPage } from './ZoneBoard';
import { groupIN } from './zoneBoard/types';
import type { Board, Card, ChartData, Detail, Signals, Zone } from './zoneBoard/types';

const mockApi = vi.hoisted(() => vi.fn());
vi.mock('../api', () => ({ apiRequest: mockApi }));
vi.mock('../../api', () => ({ apiRequest: mockApi }));
// TEST DATA ONLY: a stand-in for the canvas chart library, which jsdom cannot draw. It records what the page asked it to plot.
const lw = vi.hoisted(() => ({ candles: [] as unknown[], created: 0, primitives: 0 }));
vi.mock('lightweight-charts', () => {
  const nul = () => null;
  const scale = { applyOptions: () => undefined, width: () => 0, height: () => 0, subscribeVisibleLogicalRangeChange: () => undefined, getVisibleLogicalRange: nul, setVisibleLogicalRange: () => undefined, fitContent: () => undefined, logicalToCoordinate: nul, timeToCoordinate: nul, coordinateToLogical: nul, coordinateToTime: nul, scrollToRealTime: () => undefined };
  const series = (kind: string) => ({ setData: (d: unknown[]) => { if (kind === 'c') lw.candles = [...d]; }, update: (d: unknown) => { if (kind === 'c') lw.candles = [...lw.candles, d]; }, applyOptions: () => undefined, createPriceLine: () => ({ applyOptions: () => undefined }), removePriceLine: () => undefined, priceToCoordinate: nul, coordinateToPrice: nul, priceScale: () => scale, setMarkers: () => undefined, attachPrimitive: (q: unknown) => { lw.primitives += 1; void q; }, detachPrimitive: () => undefined });
  const createChart = () => { lw.created += 1; return { addSeries: (k: string) => series(k), priceScale: () => scale, timeScale: () => scale, subscribeCrosshairMove: () => undefined, unsubscribeCrosshairMove: () => undefined, applyOptions: () => undefined, remove: () => undefined, resize: () => undefined }; };
  return { createChart, CandlestickSeries: 'c', LineSeries: 'l', HistogramSeries: 'h', LineStyle: { Solid: 0, Dotted: 1, Dashed: 2, LargeDashed: 3, SparseDotted: 4 }, CrosshairMode: { Normal: 0, Magnet: 1, Hidden: 2 } };
});
HTMLCanvasElement.prototype.getContext = (() => null) as unknown as HTMLCanvasElement['getContext'];
afterEach(() => { cleanup(); mockApi.mockReset(); });

// TEST DATA ONLY: hand-made API payloads. Nothing here is market data.
const zone = (direction: 'bullish' | 'bearish', o: Partial<Zone> = {}): Zone => ({
  direction, lo: '99.00', hi: '100.00', status: 'fresh', zone_index: 3, impulse_index: 4, touch_index: null, zone_time: '2026-12-02T04:00:00+00:00', impulse_time: '2026-12-02T04:05:00+00:00', touch_time: null,
  age_candles: 6, distance_pct: 0.4, inside: false, invalidation: '99.00', atr: '0.80', impulse_range: '4.30', range_x_atr: 5.4, break_level: '100.60', volume_x: 3,
  checks: [{ key: 'impulse', label: 'Impulse range is at least 1.8 x ATR(14)', pass: true }, { key: 'at_poc', label: 'Zone sits within one price bin of the volume point of control', pass: null }], passed: 3, next_level: { price: '104.00', kind: 'swing high' }, reward_risk: 2.5, ...o,
});
const profile = { low: '98.00', high: '104.00', step: '0.23', up: [5, 9, 3, 1], down: [2, 4, 1, 0], poc: 1, poc_price: '99.00', method: 'approximation' };
const card = (symbol: string, direction: 'bullish' | 'bearish', o: Partial<Card> = {}): Card => ({ symbol, instrument_id: `id-${symbol}`, name: `${symbol} Ltd`, sector: 'Industrials', fno: false, held: false, last: '101.50', change_pct: 1.25, vwap: '100.80', zone: zone(direction), profile, context: { delivery: { pct: '72.3', day: '2026-12-02', current: true, prior_avg: '50.0', prior_n: 8 }, oi: { oi: 1250000, day: '2026-11-04', current: false, change_pct: null, note: null } }, ...o });
const board = (o: Partial<Board> = {}): Board => ({
  label: 'Decision support, not investment advice.', built_at: '2026-12-02T10:00:00+00:00', state: { feed: 'closed', session_date: '2026-12-02', market_open: false, note: 'Market closed. Zones are from the 02 Dec 2026 session.' },
  params: { impulse_atr: 1.8, atr_len: 14, break_bars: 5, back_bars: 5, volume_x: 1.5, profile_bins: 26, max_distance_pct: 3, thin_zero_share: 0.2, stale_minutes: 10, candle: '5m' },
  universe: { selected: 'all', counts: { all: 3, fno: 1, held: 1 }, held_total: 1, note: 'Tracked NSE equities with stored 1-minute bars; this is not an index constituent list.' },
  pulse: { up: 2, down: 1, total: 3, sectors: [{ sector: 'Industrials', avg_pct: 0.5, share_up: 0.66, n: 3 }], leading: { sector: 'Industrials', avg_pct: 0.5, share_up: 0.66, n: 3 }, lagging: null, points: [{ symbol: 'AAA', pct: 1.2 }, { symbol: 'BBB', pct: -0.8 }] },
  strength_board: { bullish: [{ symbol: 'AAA', instrument_id: 'id-AAA', sector: 'Industrials', fno: true, change_pct: 1.2, daily_atr_pct: 1.5, strength: 0.8, adtv_crore: 50, has_live_zone: true }],
    bearish: [{ symbol: 'BBB', instrument_id: 'id-BBB', sector: 'Industrials', fno: true, change_pct: -0.8, daily_atr_pct: 2.0, strength: -0.4, adtv_crore: 30, has_live_zone: false }],
    unscored: 0, sectors_bullish: [], sectors_bearish: [], methodology: 'Strength = move from today\'s open, divided by the stock\'s own ATR(14) as a percent of price.' },
  bullish: [card('AAA', 'bullish', { held: true }), card('CCC', 'bullish')], bullish_total: 2, bullish_untradeable_hidden: 0, bullish_offset: 0,
  bearish: [card('BBB', 'bearish', { change_pct: -0.8 })], bearish_total: 1, bearish_untradeable_hidden: 0, bearish_offset: 0, show_untradeable: false,
  grid: Array.from({ length: 75 }, (_, i) => `${String(Math.floor((555 + 5 * i) / 60)).padStart(2, '0')}:${String((555 + 5 * i) % 60).padStart(2, '0')}`),
  paths: [{ symbol: 'AAA', p: [0, 0.4, 1.2, ...Array(72).fill(null)] }, { symbol: 'BBB', p: [0, -0.3, -0.8, ...Array(72).fill(null)] }],
  hidden: { total: 2, by_reason: { behind: 1, thin_volume: 1 }, examples: [{ symbol: 'OLDCO', reason: 'behind', detail: 'Newest bars are from 01 Dec 2026, not 02 Dec 2026.' }, { symbol: 'THINCO', reason: 'thin_volume', detail: '40% of this session\'s 5-minute candles have no volume (limit 20%).' }] },
  coverage: { stocks_shown: 3, stocks_hidden: 2, sector_known_share: 0.6, volume_note: 'Volume at price is built from 1-minute bars (an approximation).', delivery_latest: '2026-12-02', oi_latest: '2026-11-04' }, ...o,
});
const detail = (symbol: string, direction: 'bullish' | 'bearish'): Detail => ({
  label: 'x', state: board().state, params: board().params, symbol, instrument_id: `id-${symbol}`, name: `${symbol} Ltd`, sector: 'Industrials', fno: true, held: symbol === 'AAA', last: '101.50', day_open: '99.50', change_pct: 1.25, vwap_last: '100.80',
  live_zones: { [direction]: zone(direction) }, context: { delivery: { pct: '72.3', day: '2026-12-02', current: true, prior_avg: '50.0', prior_n: 8 }, oi: null,
    depth: symbol === 'AAA' ? { bid: '101.45', bid_qty: 1200, ask: '101.55', ask_qty: 800, total_buy_qty: 30000, total_sell_qty: 10000, buy_share: 0.75, spread_pct: 0.099, captured_at: '2026-12-02T09:50:00+00:00', current: false } : null,
    live: symbol === 'AAA' ? { last_price: '101.60', last_trade_at: '2026-12-02T09:54:30+00:00', day_open: '100.00', day_high: '102.00', day_low: '99.50', day_volume: 2345678, received_at: '2026-12-02T09:54:31+00:00', current: true } : null }, session_date: '2026-12-02',
  candles: Array.from({ length: 30 }, (_, i) => ({ t: `2026-12-02T0${3 + Math.floor((45 + 5 * i) / 60)}:${String((45 + 5 * i) % 60).padStart(2, '0')}:00+00:00`, o: '100.00', h: '101.00', l: '99.50', c: i % 2 ? '100.40' : '100.10', v: 1000 })),
  vwap: Array(30).fill('100.20'), zones: [zone(direction)], levels: { resistance: [{ price: '104.00', kind: 'swing high' }], support: [{ price: '98.50', kind: 'swing low' }] }, profile, zero_volume_share: 0,
});
const chartData = (symbol: string, tf: string): ChartData => ({
  symbol, tf, candles: Array.from({ length: tf === '15m' ? 10 : 30 }, (_, i) => ({ t: `2026-12-02T0${4 + Math.floor(i / 12)}:${String((i % 12) * 5).padStart(2, '0')}:00+00:00`, o: '100.00', h: '101.00', l: '99.50', c: '100.40', v: 1000 })),
  vwap: Array(tf === '15m' ? 10 : 30).fill('100.20'), anchored_vwap: Array(tf === '15m' ? 10 : 30).fill('100.10'), anchor: { index: 3, rule: 'From the order block candle' }, build_up: Array(tf === '15m' ? 10 : 30).fill(null), build_up_note: 'Futures OI is daily, so each day shows one build-up.',
} as unknown as ChartData);
const spokes = ['oi', 'options', 'vwap', 'profile', 'rsi', 'price_action', 'delivery', 'sector'];
const signalsOf = (symbol: string, o: Partial<Signals> = {}): Signals => ({
  label: 'x', symbol, options: { available: false, reason: 'No option chain is stored for this stock.' },
  spokes: spokes.map((key, i) => ({ key, label: `Signal ${key}`, value: key === 'options' ? null : 60 + i, component: key === 'options' ? null : 1, reason: key === 'options' ? 'No option chain' : `reason ${key}` })),
  score: 4.2, score_known: 5, conviction: 71, range: { lo: '98.10', hi: '104.90', sessions: 3, daily_atr: '1.96', to: null }, method: 'Score: sum of the parts.', ...o,
} as unknown as Signals);
const route = (b: Board, book?: (sym: string) => unknown) => (path: string) => {
  const bk = /^\/zone-board\/stocks\/([^/?]+)\/book/.exec(path);
  if (bk) return Promise.resolve(book ? book(decodeURIComponent(bk[1])) : { symbol: decodeURIComponent(bk[1]), depth: null, live: null });
  const m = /^\/zone-board\/stocks\/([^/?]+)\/(chart|signals)/.exec(path);
  if (m) return Promise.resolve(m[2] === 'chart' ? chartData(decodeURIComponent(m[1]), /tf=(\w+)/.exec(path)?.[1] ?? '5m') : signalsOf(decodeURIComponent(m[1])));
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
    expect(within(d).getAllByText('1:2.5').length).toBeGreaterThan(0);
    expect(within(d).getByText(/volume point of control \(unknown: not enough data\)/)).toBeTruthy();          // an unknown check says unknown, not failed
    expect(within(d).getByText(/the plan above is a hypothetical reference/)).toBeTruthy();
  });

  it('C1: shows a hypothetical trade plan built from the zone\'s own stop, target and net R:R', async () => {
    mockApi.mockImplementation(route(board()));
    render(<ZoneBoardPage />);
    const d = await screen.findByRole('region', { name: 'AAA zone chart' });
    const plan = within(d).getByLabelText('Hypothetical trade plan for this zone');
    expect(within(plan).getByText('98.92')).toBeTruthy();   // stop = zone lo (99.00) - 0.1 x ATR (0.80)
    expect(within(plan).getByText('104.00')).toBeTruthy();  // target = the stored next level
    expect(within(plan).getByText('2.58')).toBeTruthy();    // risk per share = |entry 101.50 - stop 98.92|
    expect(within(plan).getByText('1:2.5')).toBeTruthy();
  });

  it('shows delivery % and open interest with their dates; an old OI day is dated and an unknown one is a dash', async () => {
    mockApi.mockImplementation(route(board()));
    render(<ZoneBoardPage />);
    const d = await screen.findByRole('region', { name: 'AAA zone chart' });
    expect(within(d).getByText('72.3% (avg 50.0%)')).toBeTruthy();
    const dd = (label: string) => within(d).getByText(label, { selector: 'dt' }).nextElementSibling?.textContent;
    expect(dd('Futures OI')).toBe('—');                                                              // OI unknown for the selected stock: a dash, never zero
    expect(dd('Bid / ask')).toBe('101.45 × 1,200 / 101.55 × 800 · spread 0.10% (as of 03:20 pm)');  // an old read is dated, never passed off as current
    expect(dd('Order book')).toBe('30,000 buy vs 10,000 sell · 75% buy (as of 03:20 pm)');
    expect(dd('Price')).toBe('101.60 INR · live, last trade 03:24 pm');                     // the live feed's price while it is current
    expect(dd('Day volume')).toBe('23,45,678 shares');
    expect(screen.getAllByText(/Delivery 72.3%/).length).toBeGreaterThan(0);
    expect(screen.queryByText(/^OI /)).toBeNull();                                                 // a card's OI chip is hidden when the figure is older than 3 days
    expect(screen.getByText(/Latest stored day: 04 Nov 2026/)).toBeTruthy();
  });

  it('while the market is live, the open stock\'s bid/ask, five-level book and price are read every second', async () => {
    const at = new Date().toISOString();
    let n = 0;
    const book = (symbol: string) => {
      n += 1;
      const bid = (101.45 + n * 0.05).toFixed(2);
      return { symbol, live: { last_price: bid, last_trade_at: '2026-12-15T09:55:00Z', day_open: '100.00', day_high: '102.00', day_low: '99.00', day_volume: 2400000 + n, received_at: at, current: true },
        depth: { bid, bid_qty: 1200, ask: '102.00', ask_qty: 800, total_buy_qty: 30000, total_sell_qty: 10000, buy_share: 0.75, spread_pct: 0.1, captured_at: at, current: true, source: 'live feed',
          levels: [{ bid, bid_qty: 1200, bid_orders: 14, ask: '102.00', ask_qty: 800, ask_orders: 6 }, ...Array(4).fill({ bid: null, bid_qty: null, bid_orders: null, ask: null, ask_qty: null, ask_orders: null })] } };
    };
    mockApi.mockImplementation(route(board({ state: { feed: 'live', session_date: '2026-12-15', market_open: true, note: 'Live.' } }), book));
    render(<ZoneBoardPage />);
    const d = await screen.findByRole('region', { name: 'AAA zone chart' });
    const dd = (label: string) => within(d).getByText(label, { selector: 'dt' }).nextElementSibling?.textContent;
    await waitFor(() => expect(dd('Bid / ask')).toMatch(/^101\.50 × 1,200 \/ 102\.00 × 800/));
    const ladder = await within(d).findByRole('table', { name: 'Five best bid and ask levels' });
    expect(within(ladder).getAllByRole('row')).toHaveLength(6);                                   // header and five levels
    expect(within(ladder).getAllByText('—').length).toBeGreaterThan(0);                            // an empty level is a dash, never zero
    await waitFor(() => expect(dd('Bid / ask')).toMatch(/^101\.55 /), { timeout: 2500 });       // the next second's read replaces it
    expect(mockApi.mock.calls.filter(([p]) => String(p).endsWith('/AAA/book')).length).toBeGreaterThanOrEqual(2);
  });

  it('the zone chart loads 5-minute candles, switches candle size, and its layers can be turned off', async () => {
    mockApi.mockImplementation(route(board()));
    render(<ZoneBoardPage />);
    const d = await screen.findByRole('region', { name: 'AAA zone chart' });
    await waitFor(() => expect(mockApi).toHaveBeenCalledWith('/zone-board/stocks/AAA/chart?tf=5m&direction=bullish'));
    await waitFor(() => expect(lw.candles.length).toBe(30), { timeout: 4000 });   // the candles stream in over the intro
    fireEvent.click(within(d).getByRole('button', { name: '15 min' }));
    await waitFor(() => expect(mockApi).toHaveBeenCalledWith('/zone-board/stocks/AAA/chart?tf=15m&direction=bullish'));
    await waitFor(() => expect(lw.candles.length).toBe(10), { timeout: 4000 });
    const walls = within(d).getByRole('button', { name: /Option OI walls/ });
    expect(walls.getAttribute('aria-pressed')).toBe('true');
    fireEvent.click(walls);
    expect(walls.getAttribute('aria-pressed')).toBe('false');
    expect(within(d).getByText(/Anchored VWAP \(dashed\): from the order block candle/)).toBeTruthy();
    expect(within(d).getByRole('button', { name: 'Zoom in' })).toBeTruthy();
    expect(within(d).getByRole('button', { name: 'Pan left' })).toBeTruthy();
    expect(lw.primitives).toBeGreaterThan(0);   // the markings are painted by the chart itself, as a series primitive
  });

  it('the signal radar shows the score, the range and a dash for a signal with no data', async () => {
    mockApi.mockImplementation(route(board()));
    render(<ZoneBoardPage />);
    const d = await screen.findByRole('region', { name: 'AAA zone chart' });
    const sig = await within(d).findByRole('region', { name: 'AAA signals' });
    expect(mockApi).toHaveBeenCalledWith('/zone-board/stocks/AAA/signals');
    expect(within(sig).getByText(/7 of 8 with data/)).toBeTruthy();
    expect(within(sig).getAllByText('—').length).toBeGreaterThan(0);                              // the options spoke has no data: a dash, never a number
    expect(within(sig).getByText(/No data, left out of the score/)).toBeTruthy();
    expect(within(sig).getByText(/98\.10 to 104\.90 over 3 sessions/)).toBeTruthy();
    expect(within(sig).getByRole('img', { name: /Eight-signal radar/ })).toBeTruthy();
  });

  it('leaders and order flow list the top stocks each side and open one on click', async () => {
    mockApi.mockImplementation(route(board()));
    render(<ZoneBoardPage />);
    await screen.findByRole('region', { name: 'AAA zone chart' });
    const leaders = screen.getByRole('region', { name: 'Leaders' });
    expect(within(leaders).getAllByText(/\(estimate\)/).length).toBeGreaterThan(0);
    const flow = screen.getByRole('region', { name: 'Order flow' });
    const scrolled = vi.fn();
    Element.prototype.scrollIntoView = scrolled;
    fireEvent.click(within(flow).getByRole('button', { name: /^BBB, rank 1 bearish/ }));
    await waitFor(() => expect(screen.getByRole('region', { name: 'BBB zone chart' })).toBeTruthy());
    expect(scrolled).toHaveBeenCalled();   // the chart is further down the page, so a tile brings it into view
    expect(mockApi).toHaveBeenCalledWith('/zone-board/stocks/BBB/signals');
  });

  it('OI more than 3 days older than the session is hidden with its last stored date; a recent one is shown', async () => {
    const withOi = (day: string) => board({ bullish: [card('AAA', 'bullish', { fno: true, context: { delivery: null, oi: { oi: 1250000, day, current: false, change_pct: 2.5, note: null } } })], bullish_total: 1, bearish: [], bearish_total: 0 });
    mockApi.mockImplementation(route(withOi('2026-11-04')));
    const { unmount } = render(<ZoneBoardPage />);
    await screen.findByRole('region', { name: 'AAA zone chart' });
    expect(screen.queryByText(/^OI 12,50,000/)).toBeNull();
    unmount();
    mockApi.mockImplementation(route(withOi('2026-12-01')));
    render(<ZoneBoardPage />);
    await screen.findByRole('region', { name: 'AAA zone chart' });
    expect(screen.getByText(/^OI 12,50,000 \(\+2\.5%\)/)).toBeTruthy();
  });

  it('a feed that is behind gets a strong "Not live" banner; the page has one title, and the how-to-read note can be closed for good', async () => {
    mockApi.mockImplementation(route(board({ state: { feed: 'behind', session_date: '2026-12-01', market_open: true, note: 'The market is open but the newest stored bars are from 01 Dec 2026.' } })));
    window.localStorage.removeItem('zone-board-explainer-closed');
    const { unmount } = render(<ZoneBoardPage />);
    await screen.findByText('Not live.');
    expect(screen.queryByRole('heading', { name: 'Zone board' })).toBeNull();                         // the app header already carries the title
    expect(screen.getByLabelText('How to read the zone board')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Got it' }));
    expect(screen.queryByLabelText('How to read the zone board')).toBeNull();
    unmount();
    render(<ZoneBoardPage />);
    await screen.findByText('Not live.');
    expect(screen.queryByLabelText('How to read the zone board')).toBeNull();                          // stays closed on the next visit
    window.localStorage.removeItem('zone-board-explainer-closed');
  });

  it('the selected stock links to its stock page, carrying the board state for the way back', async () => {
    mockApi.mockImplementation(route(board()));
    const open = vi.fn();
    render(<ZoneBoardPage onOpenInstrument={open} />);
    await screen.findByRole('region', { name: 'AAA zone chart' });
    fireEvent.click(screen.getByRole('button', { name: 'Open stock page' }));
    expect(open).toHaveBeenCalledWith('id-AAA', { universe: 'all', showUntradeable: false, sel: { symbol: 'AAA', direction: 'bullish' } });
  });

  it('reopening with the carried-back state restores the same filter and selection', async () => {
    mockApi.mockImplementation(route(board()));
    render(<ZoneBoardPage initialState={{ universe: 'fno', showUntradeable: true, sel: { symbol: 'AAA', direction: 'bullish' } }} />);
    await screen.findByRole('region', { name: 'AAA zone chart' });
    expect(screen.getByRole('button', { name: /^F&O/ }).getAttribute('aria-pressed')).toBe('true');
  });

  it('a tested zone states how many candles old it is and the elapsed time, not a bare candle count', async () => {
    mockApi.mockImplementation(route(board({ bullish: [card('AAA', 'bullish', { held: true, zone: zone('bullish', { status: 'tested', age_candles: 6 }) }), card('CCC', 'bullish')] })));
    render(<ZoneBoardPage />);
    await screen.findByRole('region', { name: 'AAA zone chart' });
    expect(screen.getByText('tested · zone formed 6 candles (30m) ago')).toBeTruthy();
  });

  it('"My holdings" with no open positions explains why, not a data-check failure', async () => {
    const empty = board({
      universe: { selected: 'held', counts: { all: 3, fno: 1, held: 0 }, held_total: 0, note: board().universe.note },
      pulse: { up: 0, down: 0, total: 0, sectors: [], leading: null, lagging: null, points: [] },
      bullish: [], bearish: [], bullish_total: 0, bearish_total: 0,
    });
    mockApi.mockImplementation((path: string) => (path.includes('universe=held') ? Promise.resolve(empty) : route(board())(path)));
    render(<ZoneBoardPage />);
    await screen.findByRole('region', { name: 'AAA zone chart' });
    fireEvent.click(screen.getByRole('button', { name: /^My holdings/ }));
    await waitFor(() => expect(screen.getByText('You hold no open positions, so there is nothing to show here.')).toBeTruthy());
  });

  it('picking another card loads that stock; a bearish pick draws the bearish chart', async () => {
    mockApi.mockImplementation(route(board()));
    render(<ZoneBoardPage />);
    await waitFor(() => expect(screen.getByRole('region', { name: 'AAA zone chart' })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: /^BBB, bearish zone/ }));
    await waitFor(() => expect(screen.getByRole('region', { name: 'BBB zone chart' })).toBeTruthy());
    expect(within(screen.getByRole('region', { name: 'BBB zone chart' })).getByText('Watch · bearish')).toBeTruthy();
    expect(mockApi).toHaveBeenCalledWith('/zone-board/stocks/BBB');
  });

  it('changing the universe asks the API for that universe', async () => {
    mockApi.mockImplementation(route(board()));
    render(<ZoneBoardPage />);
    await waitFor(() => expect(screen.getByRole('region', { name: 'Bullish zones' })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: /^F&O/ }));
    await waitFor(() => expect(mockApi).toHaveBeenCalledWith('/zone-board?universe=fno&show_untradeable=false'));
  });

  it('when the board is behind, the banner says when the last candle fetch ran and why it failed', async () => {
    mockApi.mockImplementation(route(board({ state: { feed: 'behind', session_date: '2026-12-01', market_open: true, note: 'The market is open but the newest stored bars are from 01 Dec 2026.',
      fetch: { at: '2026-12-02T05:30:00Z', stored: 0, failed: 220, skipped: 0, reason: 'provider_history_unavailable: DH-901' } } })));
    render(<ZoneBoardPage />);
    await screen.findByText(/Last candle fetch 11:00 IST: 0 stocks updated, 220 failed; commonest failure: provider_history_unavailable: DH-901\./);
  });

  it('when no candle fetch has run, the behind banner says so', async () => {
    mockApi.mockImplementation(route(board({ state: { feed: 'behind', session_date: '2026-12-01', market_open: true, note: 'Behind.', fetch: null } })));
    render(<ZoneBoardPage />);
    await screen.findByText(/No candle fetch has run since the last restart\./);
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

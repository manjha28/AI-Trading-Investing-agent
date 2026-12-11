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
  live_zones: { [direction]: zone(direction) }, context: { delivery: { pct: '72.3', day: '2026-12-02', current: true, prior_avg: '50.0', prior_n: 8 }, oi: null }, session_date: '2026-12-02',
  candles: Array.from({ length: 30 }, (_, i) => ({ t: `2026-12-02T0${3 + Math.floor((45 + 5 * i) / 60)}:${String((45 + 5 * i) % 60).padStart(2, '0')}:00+00:00`, o: '100.00', h: '101.00', l: '99.50', c: i % 2 ? '100.40' : '100.10', v: 1000 })),
  vwap: Array(30).fill('100.20'), zones: [zone(direction)], levels: { resistance: [{ price: '104.00', kind: 'swing high' }], support: [{ price: '98.50', kind: 'swing low' }] }, profile, zero_volume_share: 0,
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
    expect(within(d).getByText('—', { selector: 'dd' })).toBeTruthy();                           // OI unknown for the selected stock: a dash, never zero
    expect(screen.getAllByText(/Delivery 72.3%/).length).toBeGreaterThan(0);
    expect(screen.queryByText(/^OI /)).toBeNull();                                                 // a card's OI chip is hidden when the figure is older than 3 days
    expect(screen.getByText(/Latest stored day: 04 Nov 2026/)).toBeTruthy();
  });

  it('the chart pans and zooms: buttons and keys change what is visible, reset restores it', async () => {
    mockApi.mockImplementation(route(board()));
    render(<ZoneBoardPage />);
    const d = await screen.findByRole('region', { name: 'AAA zone chart' });
    const svg = within(d).getByRole('img', { name: /completed 5-minute candles/ });
    const reset = within(d).getByRole('button', { name: 'Reset' }) as HTMLButtonElement;
    expect(reset.disabled).toBe(true);                                                           // nothing zoomed yet
    fireEvent.click(within(d).getByRole('button', { name: 'Zoom in' }));
    expect(reset.disabled).toBe(false);
    fireEvent.keyDown(svg, { key: 'ArrowLeft' });
    fireEvent.keyDown(svg, { key: '0' });
    expect(reset.disabled).toBe(true);
    fireEvent.keyDown(svg, { key: '+' });
    expect(reset.disabled).toBe(false);
    fireEvent.click(reset);
    expect(reset.disabled).toBe(true);
  });

  it('B4: a plain wheel over the chart does nothing (the page scrolls natively); Ctrl/Cmd+wheel zooms', async () => {
    const rect = vi.spyOn(SVGElement.prototype, 'getBoundingClientRect').mockReturnValue(
      { width: 640, height: 540, left: 0, top: 0, right: 640, bottom: 540, x: 0, y: 0, toJSON: () => '' } as DOMRect);
    mockApi.mockImplementation(route(board()));
    render(<ZoneBoardPage />);
    const d = await screen.findByRole('region', { name: 'AAA zone chart' });
    const svg = within(d).getByRole('img', { name: /completed 5-minute candles/ });
    const reset = within(d).getByRole('button', { name: 'Reset' }) as HTMLButtonElement;
    expect(reset.disabled).toBe(true);
    fireEvent.wheel(svg, { deltaY: -100, clientX: 300 });               // plain wheel: must NOT zoom
    expect(reset.disabled).toBe(true);
    fireEvent.wheel(svg, { deltaY: -100, clientX: 300, ctrlKey: true }); // Ctrl+wheel: zooms
    expect(reset.disabled).toBe(false);
    fireEvent.click(reset);
    fireEvent.wheel(svg, { deltaY: -100, clientX: 300, metaKey: true }); // Cmd+wheel: zooms too
    expect(reset.disabled).toBe(false);
    rect.mockRestore();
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

  it('a dot in the pulse can be selected to read its symbol', async () => {
    mockApi.mockImplementation(route(board()));
    render(<ZoneBoardPage />);
    await screen.findByRole('region', { name: 'AAA zone chart' });
    fireEvent.click(screen.getByRole('button', { name: 'AAA +1.20%' }));
    expect(screen.getByText(/^AAA\s+\+1\.20%/, { selector: 'text' })).toBeTruthy();
  });

  it('a dot for a stock that has a zone opens that card and its chart', async () => {
    mockApi.mockImplementation(route(board()));
    render(<ZoneBoardPage />);
    await screen.findByRole('region', { name: 'AAA zone chart' });
    fireEvent.click(screen.getByRole('button', { name: 'BBB -0.80%' }));
    await waitFor(() => expect(screen.getByRole('region', { name: 'BBB zone chart' })).toBeTruthy());
  });

  it('a dot for a stock with no zone today says so plainly, and leaves the current chart alone', async () => {
    const b = board();
    mockApi.mockImplementation(route({ ...b, pulse: { ...b.pulse, points: [...b.pulse.points, { symbol: 'DDD', pct: 0.3 }] } }));
    render(<ZoneBoardPage />);
    await screen.findByRole('region', { name: 'AAA zone chart' });
    fireEvent.click(screen.getByRole('button', { name: 'DDD +0.30%' }));
    expect(screen.getByText(/^DDD\s+No zone today/, { selector: 'text' })).toBeTruthy();
    expect(screen.getByRole('region', { name: 'AAA zone chart' })).toBeTruthy();   // the chart stayed on AAA
  });

  it('a dot beyond +/-4% carries an off-scale arrow but its tooltip still reads the true percent', async () => {
    const b = board();
    mockApi.mockImplementation(route({ ...b, pulse: { ...b.pulse, points: [...b.pulse.points, { symbol: 'EEE', pct: 6.4 }] } }));
    render(<ZoneBoardPage />);
    await screen.findByRole('region', { name: 'AAA zone chart' });
    expect(screen.getByRole('button', { name: /^EEE \+6\.40%, off the plus or minus 4 percent scale/ })).toBeTruthy();
  });

  it('states the "3 or more stocks" rule under both the leading and lagging sector', async () => {
    mockApi.mockImplementation(route(board()));
    render(<ZoneBoardPage />);
    await screen.findByRole('region', { name: 'AAA zone chart' });
    expect(screen.getAllByText('Sectors with 3 or more stocks').length).toBe(2);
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

  it('the chart opens on the same default window size whether the zone is young or old', async () => {
    const N = 80;
    const candles = Array.from({ length: N }, (_, i) => ({ t: `2026-12-02T${String(3 + Math.floor((45 + 5 * i) / 60)).padStart(2, '0')}:${String((45 + 5 * i) % 60).padStart(2, '0')}:00+00:00`, o: '100.00', h: '101.00', l: '99.50', c: i % 2 ? '100.40' : '100.10', v: 1000 }));
    const wide = (symbol: string, zoneIndex: number): Detail => ({ ...detail(symbol, 'bullish'), candles, vwap: Array(N).fill('100.20'), live_zones: { bullish: zone('bullish', { zone_index: zoneIndex }) }, zones: [zone('bullish', { zone_index: zoneIndex })] });
    mockApi.mockImplementation((path: string) => {
      if (path === '/zone-board/stocks/AAA') return Promise.resolve(wide('AAA', 5));
      if (path === '/zone-board/stocks/CCC') return Promise.resolve(wide('CCC', 70));
      return Promise.resolve(board());
    });
    const { container } = render(<ZoneBoardPage />);
    await screen.findByRole('region', { name: 'AAA zone chart' });
    const candleCount = () => container.querySelectorAll('svg.zb-chart g[opacity]').length;
    await waitFor(() => expect(candleCount()).toBeLessThan(N));   // let the per-symbol windowing effect settle before snapshotting
    const aaaCount = candleCount();
    fireEvent.click(screen.getByRole('button', { name: /^CCC, bullish zone/ }));
    await waitFor(() => expect(screen.getByRole('region', { name: 'CCC zone chart' })).toBeTruthy());
    await waitFor(() => expect(candleCount()).toBe(aaaCount));
    expect(aaaCount).toBeLessThan(N);   // the fixed default window is narrower than the full 80-candle session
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

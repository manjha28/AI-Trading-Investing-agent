import { cleanup, render, screen, waitFor, within } from '@testing-library/react';
import { fireEvent } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { DailyReport, cardPrice, horizonVerdict, tradePnl, type Row } from './DailyReport';

// Test data only: a hand-written API payload, never a runtime path.
const levels = { status: 'available', entry_zone: { low: '100.00', high: '103.00' }, stop: '95.00', reference_close: '101.50', prior_high_reference: '110.00', targets: [{ label: '2R', price: '115.00' }, { label: '3.5R', price: '125.00' }], derivation: { rule: 'rule text', inputs: { atr14_wilder: 2 }, tick: '0.05' } };
const conf = { score: 72.4, band: 'High', note: 'Stop is 2.0 ATR away.', parts: [{ key: 'evidence', label: 'Evidence quality', value: 80, weight: 0.4 }] };
const engine = { headline: { horizon: 'positional', decision: 'buy_now', label: 'Buy now' }, horizons: {
  swing: { decision: 'watch', label: 'Watch', why: ['No buy setup yet.'] }, positional: { decision: 'buy_now', label: 'Buy now', why: ['Price is in the buy zone and the checks pass.'] }, long_term: { decision: 'avoid', label: 'Avoid', why: ['The evidence points against a new entry.'] },
} };
const buy = { instrument_id: 'i1', symbol: 'AAA', name: 'Alpha Ltd', held: false, quantity: null, bucket: 'buy', action: 'Can be bought', researched_at: '2026-11-20T11:00:00Z', stale: false, last_close: '101.50',
  horizons: { swing: { recommendation: 'HOLD', score: 50, confidence: 60, why_not: [] }, positional: { recommendation: 'BUY', score: 80, confidence: 80, buy_confidence: conf, why_not: [] }, long_term: { recommendation: 'AVOID', score: 30, confidence: 60, why_not: [] } },
  levels: { positional: levels }, confidence: conf, engine };
const hold = { instrument_id: 'i2', symbol: 'BBB', name: 'Beta Ltd', held: true, quantity: '10', bucket: 'hold', action: 'In your portfolio: keep holding.', researched_at: null, stale: false, horizons: {}, levels: {} };
const report = { as_of: '2026-11-21T05:00:00Z', buckets: { buy: [buy], hold: [hold], no_new_entry: [], not_enough_data: [] }, counts: { buy: 1, hold: 1, no_new_entry: 0, not_enough_data: 0 }, scope: 's', disclaimer: 'Decision support, not investment advice.', researching: [] };

// Nexus v2 payload (test data): a neutral factor-rank badge with a setup grade, and a "Set up, waiting" group.
const confV2 = { kind: 'factor_v2', score: 3095, band: 'High', label: 'High', grade: 'A', setup: { label: 'Grade A', checks: [{ key: 'direction', label: 'Engine direction is bullish', result: 'pass', reason: 'ok', veto: true }], failed_vetoes: [] },
  factor_rank: { rank: 12, of: 249, composite: 81.2, percentile: 95.2, text: 'Factor rank 12th of 249 (factor screen)' }, note: 'A screen, not a confidence.', parts: [{ key: 'trend_quality', label: 'Trend quality', value: 80, weight: 0.75 }] };
const waiting = { ...buy, instrument_id: 'i3', symbol: 'CCC', name: 'Gamma Ltd', bucket: 'setup_waiting', action: 'Set up, waiting', horizons: { positional: { recommendation: 'BUY', score: 80, confidence: 80, buy_confidence: { ...confV2, label: 'B', band: 'B', grade: 'B' }, why_not: [] } }, levels: { positional: { ...levels, entry_status: 'WAIT_FOR_ENTRY', entry_label: 'Wait for a pullback into 100.00-103.00' } }, confidence: { ...confV2, label: 'B', band: 'B', grade: 'B' } };
const reportV2 = { ...report, buckets: { buy: [{ ...buy, horizons: { positional: { recommendation: 'BUY', score: 80, confidence: 80, buy_confidence: confV2, why_not: [] } }, confidence: confV2 }], setup_waiting: [waiting], hold: [hold], no_new_entry: [], not_enough_data: [] }, counts: { buy: 1, setup_waiting: 1, hold: 1, no_new_entry: 0, not_enough_data: 0 } };
const mockApi = vi.fn((..._args: unknown[]): Promise<unknown> => Promise.resolve(report));
vi.mock('../api', () => ({ apiRequest: (...a: unknown[]) => mockApi(...a) }));
afterEach(() => { cleanup(); vi.clearAllMocks(); });

describe('DailyReport', () => {
  it('shows the current verdict and levels without exposing its calculation score', async () => {
    const onOpen = vi.fn();
    render(<DailyReport onOpen={onOpen} />);
    await waitFor(() => expect(screen.getByText('Alpha Ltd')).toBeTruthy());
    expect(screen.getAllByText('Buy now').length).toBeGreaterThan(0);
    expect(screen.queryByRole('img', { name: /Score \d+ out of 100/ })).toBeNull();
    expect(screen.getByText('₹95.00')).toBeTruthy();
    expect(screen.getByText(/keep holding/)).toBeTruthy();
    expect(screen.getByText(/Decision support, not investment advice/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'AAA' }));
    expect(onOpen).toHaveBeenCalledWith(expect.objectContaining({ id: 'i1', symbol: 'AAA' }));
  });

  it('hides background factor rankings and keeps the active verdict visible', async () => {
    mockApi.mockImplementation(() => Promise.resolve(reportV2));
    render(<DailyReport onOpen={vi.fn()} />);
    await waitFor(() => expect(screen.getByText('Alpha Ltd')).toBeTruthy());
    expect(screen.queryByText('Factor rank 12th of 249 (factor screen)')).toBeNull();
    expect(screen.getByText('Gamma Ltd')).toBeTruthy();
    expect(screen.getAllByText(/Wait for entry/).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/^(In buy band|Wait:)/).length).toBeGreaterThan(0);                 // a short status chip; the full reason is its tooltip
    expect(screen.queryByRole('img', { name: /Score \d+ out of 100/ })).toBeNull();
    mockApi.mockImplementation(() => Promise.resolve(report));
  });

  it('v2: shows the event gate note and the unreliable event-calendar warning on a card', async () => {
    const gated = { ...buy, levels: { positional: { ...levels, event_gate: 'results on 2026-11-25 (2 session(s) ahead): no entry-now signal until it has passed.', gates: { event_calendar_note: 'EVENT CALENDAR UNRELIABLE: the NSE filings feed has not updated since 2026-11-05 (17 days).' } } } };
    mockApi.mockImplementation(() => Promise.resolve({ ...report, buckets: { ...report.buckets, buy: [gated] } }));
    render(<DailyReport onOpen={vi.fn()} />);
    await waitFor(() => expect(screen.getByText('Alpha Ltd')).toBeTruthy());
    expect(screen.getByText(/results on 2026-11-25/)).toBeTruthy();
    expect(screen.getByText(/EVENT CALENDAR UNRELIABLE/)).toBeTruthy();
    mockApi.mockImplementation(() => Promise.resolve(report));
  });

  it('does not show measured model internals on the user-facing report', async () => {
    const win = { line: 'Confidence 38% (avg setup 27%) · based on 212 similar past setups', band_label: 'High (not yet separating)', tooltip: '80% interval 31-45%.', expected_r: 0.21 };
    const card = (c: typeof confV2 & { win_confidence?: typeof win }) => ({ ...buy, horizons: { positional: { recommendation: 'BUY', score: 80, confidence: 80, buy_confidence: c, why_not: [] } }, confidence: c });
    mockApi.mockImplementation(() => Promise.resolve({ ...reportV2, buckets: { ...reportV2.buckets, buy: [card({ ...confV2, win_confidence: win })], setup_waiting: [] } }));
    const first = render(<DailyReport onOpen={vi.fn()} />);
    await waitFor(() => expect(screen.getByText('Alpha Ltd')).toBeTruthy());
    expect(screen.queryByText(/based on 212 similar past setups/)).toBeNull();
    first.unmount();
    mockApi.mockImplementation(() => Promise.resolve({ ...reportV2, buckets: { ...reportV2.buckets, buy: [card(confV2)], setup_waiting: [] } }));
    render(<DailyReport onOpen={vi.fn()} />);
    await waitFor(() => expect(screen.getByText('Alpha Ltd')).toBeTruthy());
    expect(screen.queryByText(/similar past setups/)).toBeNull();
    mockApi.mockImplementation(() => Promise.resolve(report));
  });

  it('does not show stored model outcome details', async () => {
    const withLine = { ...confV2, measured_line: 'T1 before stop in 34% of 119 past setups, average +0.41R after costs' };
    const card = (c: typeof confV2) => ({ ...buy, horizons: { positional: { recommendation: 'BUY', score: 80, confidence: 80, buy_confidence: c, why_not: [] } }, confidence: c });
    mockApi.mockImplementation(() => Promise.resolve({ ...reportV2, buckets: { ...reportV2.buckets, buy: [card(withLine)], setup_waiting: [] } }));
    const first = render(<DailyReport onOpen={vi.fn()} />);
    await waitFor(() => expect(screen.getByText('Alpha Ltd')).toBeTruthy());
    expect(screen.queryByText(/T1 before stop in 34% of 119 past setups/)).toBeNull();
    first.unmount();
    mockApi.mockImplementation(() => Promise.resolve({ ...reportV2, buckets: { ...reportV2.buckets, buy: [card(confV2)], setup_waiting: [] } }));
    render(<DailyReport onOpen={vi.fn()} />);
    await waitFor(() => expect(screen.getByText('Alpha Ltd')).toBeTruthy());
    expect(screen.queryByText(/past setups/)).toBeNull();
    mockApi.mockImplementation(() => Promise.resolve(report));
  });

  it('sorts Buy now alphabetically without showing a score and hides missing prior highs', async () => {
    const mk = (id: string, sym: string, shown: number, headline: number, withPrior: boolean) => ({ ...buy, instrument_id: id, symbol: sym, name: `${sym} Ltd`,
      horizons: { positional: { recommendation: 'BUY', score: 80, confidence: 80, buy_confidence: { ...conf, score: shown }, why_not: [] } }, confidence: { ...conf, score: headline },
      levels: { positional: { ...levels, prior_high_reference: withPrior ? '110.00' : undefined } } });
    mockApi.mockImplementation(() => Promise.resolve({ ...report, buckets: { ...report.buckets, buy: [mk('a', 'AAA', 71, 90, true), mk('b', 'BBB', 75, 80, false), mk('c', 'CCC', 72, 70, true)] }, counts: { ...report.counts, buy: 3 } }));
    render(<DailyReport onOpen={vi.fn()} />);
    await waitFor(() => expect(screen.getByText('BBB Ltd')).toBeTruthy());
    const order = screen.getAllByRole('button').map((b) => b.textContent).filter((t) => ['AAA', 'BBB', 'CCC'].includes(t ?? ''));
    expect(order.slice(0, 3)).toEqual(['AAA', 'BBB', 'CCC']);
    expect(screen.getAllByText(/prior high/).length).toBe(2);                                    // BBB has no prior high: that part of the line is hidden, not "prior high —"
    expect(screen.queryByText(/prior high —/)).toBeNull();
    mockApi.mockImplementation(() => Promise.resolve(report));
  });

  it('explains a horizon without data instead of printing "No data"', async () => {
    const short = { ...hold, instrument_id: 'i9', symbol: 'NEWCO', name: 'New Co Ltd', held: false, quantity: null, bucket: 'not_enough_data', action: 'Insufficient evidence: no annual statements stored.', researched_at: '2026-11-20T11:00:00Z',
      horizons: { positional: { recommendation: 'INSUFFICIENT_EVIDENCE', score: null, confidence: null, why_not: [], data_note: 'Listed recently: only 2 weekly candles stored; positional needs 40' } } };
    mockApi.mockImplementation(() => Promise.resolve({ ...report, buckets: { ...report.buckets, not_enough_data: [short] }, counts: { ...report.counts, not_enough_data: 1 } }));
    render(<DailyReport onOpen={vi.fn()} />);
    await waitFor(() => expect(screen.getByText(/Listed recently: only 2 weekly candles stored; positional needs 40/)).toBeTruthy());
    mockApi.mockImplementation(() => Promise.resolve(report));
  });
});

describe('DailyReport · compact payload, full card on demand', () => {
  it('fetches a card in full only when its verdict reason is opened', async () => {
    const compact = { ...buy, confidence: { ...conf, parts: undefined }, horizons: { ...buy.horizons, positional: { ...buy.horizons.positional, buy_confidence: { ...conf, parts: undefined } } } };
    mockApi.mockImplementation((path: unknown) => Promise.resolve(String(path).startsWith('/research/daily-report/i1') ? buy : { ...report, buckets: { ...report.buckets, buy: [compact] } }));
    render(<DailyReport onOpen={vi.fn()} />);
    await screen.findByText('Alpha Ltd');
    expect(mockApi.mock.calls.some((c) => String(c[0]) === '/research/daily-report/i1')).toBe(false);   // nothing is fetched per card up front
    fireEvent.click(await screen.findByText('Why this verdict?'));
    expect(await screen.findByText(/Price is in the buy zone/)).toBeTruthy();
    expect(mockApi.mock.calls.filter((c) => String(c[0]) === '/research/daily-report/i1').length).toBe(1);
    mockApi.mockImplementation(() => Promise.resolve(report));
  });
});

describe('DailyReport · every horizon button is clickable', () => {
  it('opens a Hold horizon and explains it instead of leaving a dead button', async () => {
    const withWhy = { ...buy, horizons: { ...buy.horizons, swing: { recommendation: 'HOLD', score: 50, confidence: 60, why_not: ['Trend is flat'], data_note: null } }, engine: { ...engine, horizons: { ...engine.horizons, swing: { decision: 'watch', label: 'Hold', why: ['Trend is flat.'] } } } };
    mockApi.mockImplementation(() => Promise.resolve({ ...report, buckets: { ...report.buckets, buy: [withWhy] } }));
    render(<DailyReport onOpen={vi.fn()} />);
    const swing = await screen.findByRole('tab', { name: /Swing/ });
    expect((swing as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(swing);
    expect(await screen.findByText(/Swing: Hold\./)).toBeTruthy(); expect(screen.getAllByText(/Trend is flat/).length).toBeGreaterThan(0);
    mockApi.mockImplementation(() => Promise.resolve(report));
  });
});

describe('DailyReport · card header (24 Nov layout)', () => {
  it('shows the price line, one short evidence chip, and no band while the measured result is not yet separating; the full sentence sits in the Why fold', async () => {
    const wc = { line: 'Measured win rate 50% (avg setup 38%) · based on 118 similar past setups', band: 'Medium', band_label: 'Medium (not yet separating)', tooltip: 'interval 40-60%', expected_r: 0.12 };
    const c = { ...conf, win_confidence: wc };
    const card = { ...buy, price: { value: '2040.5', kind: 'ltp', as_of: '2026-11-24T07:35:00Z', change: '12.4', change_pct: '0.61', stale: false }, horizons: { ...buy.horizons, positional: { ...buy.horizons.positional, buy_confidence: c } }, confidence: c };
    mockApi.mockImplementation(() => Promise.resolve({ ...report, buckets: { ...report.buckets, buy: [card] } }));
    render(<DailyReport onOpen={vi.fn()} />);
    await screen.findByText('Alpha Ltd');
    expect(screen.getByText('₹2,040.50')).toBeTruthy();                                              // current price in large type
    expect(screen.getByText(/\+₹12\.40 \(\+0\.61%\)/)).toBeTruthy(); expect(screen.getByText(/as of 13:05 IST/)).toBeTruthy();
    expect(screen.queryByText(/Win rate 50%/)).toBeNull();
    expect(screen.queryByRole('img', { name: /Score \d+ out of 100/ })).toBeNull();
    expect(screen.queryByText('High')).toBeNull();
    expect(screen.queryByText(/Measured win rate 50%/)).toBeNull();
    mockApi.mockImplementation(() => Promise.resolve(report));
  });

  it('shows a band only when the stored calibration separates, and a stale price in grey with the word stale', async () => {
    const wc = { line: 'Measured win rate 61% (avg setup 38%) · based on 140 similar past setups', band: 'High', band_label: 'High', tooltip: null, expected_r: 0.3 };
    const c = { ...conf, win_confidence: wc };
    const card = { ...buy, price: { value: '99', kind: 'close', as_of: '2026-11-21', change: null, change_pct: null, stale: true }, horizons: { ...buy.horizons, positional: { ...buy.horizons.positional, buy_confidence: c } }, confidence: c };
    mockApi.mockImplementation(() => Promise.resolve({ ...report, buckets: { ...report.buckets, buy: [card] } }));
    render(<DailyReport onOpen={vi.fn()} />);
    await screen.findByText('Alpha Ltd');
    expect(screen.queryByRole('img', { name: /Score \d+ out of 100/ })).toBeNull();
    expect(screen.getByText(/stale/)).toBeTruthy(); expect(screen.getByText('₹99.00').closest('.rt-priceline')?.className).toContain('stale');
    mockApi.mockImplementation(() => Promise.resolve(report));
  });
});

describe('DailyReport · Buy now holds only stocks priced inside their range', () => {
  it('moves a buy stock outside its range to its own Wait for entry tiles, judged on the price shown now', async () => {
    const live = (value: string) => ({ value, kind: 'ltp', as_of: '2026-11-24T07:35:00Z', change: null, change_pct: null, stale: false });
    const mk = (id: string, sym: string, price: string) => ({ ...buy, instrument_id: id, symbol: sym, name: `${sym} Ltd`, price: live(price) });
    // research close is 101.50 (inside 100-103) for all three; only the price now decides
    mockApi.mockImplementation(() => Promise.resolve({ ...report, buckets: { ...report.buckets, buy: [mk('a', 'INRANGE', '102.00'), mk('b', 'FARUP', '112.00'), mk('c', 'JUSTUP', '104.00')] }, counts: { ...report.counts, buy: 3 } }));
    render(<DailyReport onOpen={vi.fn()} />);
    const now = await screen.findByRole('region', { name: 'Buy now' });
    const wait = screen.getByRole('region', { name: 'Wait for entry' });
    const symbols = (el: HTMLElement) => Array.from(el.querySelectorAll('.rt-sym')).map((b) => b.textContent);
    expect(symbols(now)).toEqual(['INRANGE']);
    expect(symbols(wait)).toEqual(['JUSTUP', 'FARUP']);                       // closest to its range first
    expect(screen.getByRole('button', { name: /^1\s*Buy now/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: /^2\s*Wait for entry/ })).toBeTruthy();
    mockApi.mockImplementation(() => Promise.resolve(report));
  });
});

describe('DailyReport · the other lists share one table', () => {
  it('shows hold and radar as table rows with a status, not as tiles', async () => {
    const radar = { ...hold, instrument_id: 'i7', symbol: 'RAD', name: 'Radar Ltd', held: false, quantity: null, bucket: 'radar', action: 'On radar: no range yet' };
    mockApi.mockImplementation(() => Promise.resolve({ ...report, buckets: { ...report.buckets, buy: [], radar: [radar] }, counts: { ...report.counts, buy: 0, radar: 1 } }));
    render(<DailyReport onOpen={vi.fn()} />);
    const table = await screen.findByRole('table', { name: 'Everything else' });
    expect(table.textContent).toContain('RAD'); expect(table.textContent).toContain('BBB');
    expect(document.querySelector('.rt-buy')).toBeNull();
    fireEvent.click(screen.getByRole('tab', { name: 'Radar' }));
    const only = await screen.findByRole('table', { name: 'Radar' });
    expect(only.textContent).toContain('RAD'); expect(only.textContent).not.toContain('BBB');
    mockApi.mockImplementation(() => Promise.resolve(report));
  });

  it('shows only the final verdicts in the table, with no score column', async () => {
    const eng = (decision: string, label: string) => ({ headline: { horizon: 'positional', decision, label },
      horizons: { swing: { decision: 'watch', label: 'Watch' }, positional: { decision, label }, long_term: { decision: 'watch', label: 'Watch' } } });
    const high = { ...hold, instrument_id: 'i8', symbol: 'CFHI', name: 'Conf High Ltd', engine: eng('watch', 'Watch') };
    const none = { ...hold, instrument_id: 'i9', symbol: 'CFNO', name: 'Conf None Ltd', engine: eng('not_assessable', 'Not enough data') };
    const low = { ...hold, instrument_id: 'i10', symbol: 'CFLO', name: 'Conf Low Ltd', engine: eng('avoid', 'Avoid') };
    mockApi.mockImplementation(() => Promise.resolve({ ...report, buckets: { ...report.buckets, hold: [none, low, high] }, counts: { ...report.counts, hold: 3 } }));
    render(<DailyReport onOpen={vi.fn()} />);
    const table = await screen.findByRole('table', { name: 'Everything else' });
    expect(within(table).queryByRole('columnheader', { name: 'ML rank' })).toBeNull();
    expect(within(table).queryByRole('columnheader', { name: 'Confidence' })).toBeNull();
    const rows = () => table.querySelectorAll('tr[data-row]');
    expect(Array.from(rows()).map((row) => row.textContent).join(' ')).toContain('CFHI');
    expect(Array.from(rows()).map((row) => row.textContent).join(' ')).toContain('CFLO');
    expect(Array.from(rows()).map((row) => row.textContent).join(' ')).toContain('CFNO');
    expect(rows()[0].textContent).toContain('Watch');
    mockApi.mockImplementation(() => Promise.resolve(report));
  });

  it('shows a verdict without confidence or model outcome details', async () => {
    const card = { ...report.buckets.buy[0], engine };
    mockApi.mockImplementation(() => Promise.resolve({ ...report, buckets: { ...report.buckets, buy: [card] } }));
    render(<DailyReport onOpen={vi.fn()} />);
    expect((await screen.findAllByText('Buy now')).length).toBeGreaterThan(0);
    expect(screen.queryByText(/Confidence \d+/)).toBeNull();
    expect(screen.queryByText(/expected [+-]?\d/)).toBeNull();
    expect(screen.queryByText(/Win rate/)).toBeNull();
    mockApi.mockImplementation(() => Promise.resolve(report));
  });
});

describe('horizonVerdict', () => {
  const notAssessable = { decision: 'not_assessable', label: 'Not enough data', why: ['The price data is not current, so there is no call today.'] };
  const staleRow = { ...buy, stale: false, stale_close: true, engine: { headline: null, horizons: { swing: notAssessable, positional: notAssessable, long_term: notAssessable } },
    calls: [{ instrument_id: 'i1', symbol: 'AAA', name: 'Alpha Ltd', horizon: 'positional', verdict: 'buy_on_trigger', called_on: '2026-12-15', status: 'waiting', status_text: 'Waiting for entry', result: 'open' }] } as unknown as Row;
  it('lets an open call speak for its horizon instead of a contradicting label', () => {
    expect(horizonVerdict(staleRow, 'positional').text).toBe('Waiting for entry');
  });
  it('says the price is not current when that, not missing data, holds the call back', () => {
    expect(horizonVerdict(staleRow, 'swing')).toEqual({ text: 'Price not current', tone: 'caution' });
    const fresh = { ...staleRow, stale_close: false, calls: [] } as unknown as Row;
    expect(horizonVerdict(fresh, 'long_term').text).toBe('Not enough data');
  });
});

describe('one price per card and In trade profit or loss', () => {
  const call = { horizon: 'positional', status: 'open', status_text: 'In trade', result: 'open', entry: 100, now_price: 104, last_price_on: '2026-12-16' } as never;
  it('uses the newer of the quote and the research close', () => {
    const row = { ...buy, last_close: '101.50', last_close_date: '2026-12-16', price: { value: '99.00', stale: true, as_of: '2026-12-15T10:00:00Z', kind: 'close' } } as unknown as Row;
    expect(cardPrice(row)).toBe('101.50');
    expect(cardPrice({ ...row, price: { value: '102.00', stale: false, as_of: '2026-12-18T05:00:00Z', kind: 'ltp' } } as unknown as Row)).toBe('102.00');
  });
  it('works out profit or loss on the live quote', () => {
    const row = { ...buy, price: { value: '110.00', stale: false, as_of: '2026-12-18T05:00:00Z', kind: 'ltp' } } as unknown as Row;
    const r = tradePnl(row, call);
    expect(r?.pct).toBeCloseTo(10); expect(r?.on).toBe('live');
  });
});

// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

// TEST DATA ONLY: every figure below is a fixture for these tests, not market data.
const row = {
  instrument_id: 'id-TST', symbol: 'TST', name: 'Test Ltd', held: true, quantity: '10', bucket: 'buy', action: 'Buy', researched_at: '2026-12-11T10:00:00Z', stale: false,
  horizons: {}, last_close: '100',
  levels: { positional: { status: 'available', entry_zone: { low: '98', high: '101' }, stop: '92', targets: [{ label: 'T1', price: '115' }] }, swing: null, long_term: null },
  engine: { version: 'v4', headline: { horizon: 'positional', decision: 'buy_now', label: 'Buy', confidence: 72, band: 'High' }, horizons: {
    swing: { decision: 'watch', label: 'Watch', confidence: 48, band: 'Low', why: ['Swing reason'] },
    positional: { decision: 'buy_now', label: 'Buy', confidence: 72, band: 'High', why: ['Trend and earnings agree', 'Past setups like this won 61% of the time'] },
    long_term: { decision: 'watch', label: 'Watch', confidence: null, band: null, why: [] } } },
};
const comp = (key: string, label: string, score: number | null, extra: object = {}) => ({ key, label, status: score === null ? 'blocked' : 'scored', score, interpretation: score === null ? null : `${label} reading`,
  confidence: 80, coverage_pct: 100, factors: [], missing: [], conflicts: [], blockers: score === null ? ['Too few quarters stored'] : [], risk_flags: [], notes: [], ...extra });
const metric = (key: string, value: string | null, unit = 'x') => ({ key, label: key, status: value === null ? 'unavailable' : 'calculated', value, unit, reason: null, basis: '', inputs: [], warnings: [], freshness: 'current', statement_basis: null });
const year = (end: string, revenue: string, net: string) => ({ period_type: 'annual', period_end: end, currency: 'INR', source: 'test', fetched_at: end, stale: false,
  values: { revenue: { value: revenue, field_path: 'r' }, net_income: { value: net, field_path: 'n' }, operating_margin: { value: '18.5', field_path: 'm' } } });
const brief = {
  run_id: 'r', instrument_id: 'id-TST', status: 'complete', started_at: '2026-12-11T09:00:00Z', finished_at: '2026-12-11T09:05:00Z', sources_attempted: 3, sources_succeeded: 3, failures: [], renderer: 'template', created_at: '', data_quality: [],
  sections: {
    fundamentals: { status: 'ok', snapshot: { status: 'available', values: {} }, periods: [year('2024-03-31', '1000000000', '100000000'), year('2025-03-31', '1200000000', '-20000000')] },
    technicals: { status: 'ok', message: null, interval: '1d', source: 'test', latest_bar: '2026-12-11', latest_close: '100', bars_available: 300, indicators: {
      sma_50: { value: '95', is_synthetic: false, bars_required: 50, bars_used: 50, field_path: '' }, sma_200: { value: '110', is_synthetic: false, bars_required: 200, bars_used: 200, field_path: '' },
      rsi_14: { value: '72', is_synthetic: false, bars_required: 15, bars_used: 15, field_path: '' },
      distance_to_52w_high: { value: '-20', is_synthetic: false, bars_required: 1, bars_used: 1, field_path: '' }, distance_to_52w_low: { value: '25', is_synthetic: false, bars_required: 1, bars_used: 1, field_path: '' } } },
    financials_trend: { status: 'ok', periods: [{ period_type: 'annual', period_end: '2025-03-31', currency: 'INR', values: { revenue: { value: '1200000000', year_on_year_growth_pct: '20', field_paths: [] }, net_income: { value: '-20000000', year_on_year_growth_pct: '-120', field_paths: [] } } }] },
    news: { status: 'ok', message: null, items: [], sources: [] },
    data_quality: { status: 'ok', items: [{ kind: 'unavailable', field_path: 'a', reason: 'ROCE is not stored' }, { kind: 'unavailable', field_path: 'b', reason: 'ROCE is not stored' }] },
    assessment: { model_version: 't', generated_at: '', default_horizon: 'positional', validation: { status: '', backtested: false, statement: '' }, weights: {}, thresholds: {}, sector: null, financial_sector: false, not_implemented_gates: [], horizons: {},
      components: { fundamental: comp('fundamental', 'Fundamental', 70, { factors: [{ key: 'roe', label: 'ROE', value: 21, unit: '%', sub_score: 85, basis: 'b' }] }),
        financial_trends: comp('financial_trends', 'Trends', null), valuation: comp('valuation', 'Valuation', 40, { risk_flags: ['Debt rose sharply'] }),
        technical: comp('technical', 'Technical', 55), news_sentiment: comp('news_sentiment', 'News', 60) } },
    valuation: { model_version: 't', currency: 'INR', as_of: '', price: { value: '100', as_of: null, current: true, problem: null }, data_gaps: [],
      scoring: { version: 't', status: 'scored', score: 40, label: 'Expensive', confidence: 80, coverage_pct: 100, blockers: [], sector_family: '' },
      metrics: { market_cap: metric('market_cap', '25000000000', 'INR'), pe_ttm: metric('pe_ttm', '31.25'), pb: metric('pb', null), roe: metric('roe', '21', '%') },
      peer_comparison: { status: 'available', metrics: { pe_ttm: { peer_count: 8, status: 'available', peer_median: '22' } } } },
    shareholding_history: { status: 'available', categories: [{ key: 'promoter', label: 'Promoter', points: [{ period_end: '2026-06-30', percent: '50', change_qoq: null, change_yoy: null }, { period_end: '2026-09-30', percent: '52.5', change_qoq: '2.5', change_yoy: null }] }] },
    news_highlights: { status: 'available', items: [{ headline: 'Test Ltd wins an order', summary: null, publisher: 'Test Wire', url: null, published_at: '2026-12-10T05:00:00Z', tags: [], facts: [], importance: 'high', importance_score: 9 }] },
    disclaimer: '',
  },
};

vi.mock('../api', () => ({ ApiRequestError: class extends Error {}, apiRequest: vi.fn((path: string) => Promise.resolve(path.includes('/daily-report/') ? row : brief)) }));
import { StockFullDetails } from './StockFullDetails';

afterEach(cleanup);

describe('StockFullDetails', () => {
  it('lays the research out as its own summary, not the Research page', async () => {
    render(<StockFullDetails instrumentId="id-TST" symbol="TST" onOpenResearch={() => undefined} />);
    const call = await screen.findByRole('region', { name: 'The call' });
    expect(within(call).getByText('You hold 10 shares')).toBeTruthy();
    expect(within(call).getByRole('tab', { selected: true }).textContent).toContain('Buy');               // opens on the engine's headline horizon
    expect(within(call).getByText(/Entry ₹98(\.00)?–₹101(\.00)? · Stop ₹92(\.00)? · Target ₹115/)).toBeTruthy();
    expect(within(call).getByText('Trend and earnings agree')).toBeTruthy();
    fireEvent.click(within(call).getByRole('tab', { name: /Swing/ }));
    expect(within(call).getByText('Swing reason')).toBeTruthy();
    expect(screen.queryByRole('tablist', { name: 'Research sections' })).toBeNull();                          // none of the Research page's tabs
    expect(screen.queryByText(/Scoring breakdown/)).toBeNull();
  });

  it('shows scores, key numbers, ownership, news and risks from the stored research', async () => {
    render(<StockFullDetails instrumentId="id-TST" symbol="TST" />);
    const score = await screen.findByRole('region', { name: 'Scorecard' });
    expect(within(score).getByRole('img', { name: 'Business quality 70 of 100' })).toBeTruthy();
    expect(within(score).getByText('Too few quarters stored')).toBeTruthy();                                   // a dimension that wasn't scored says why
    const val = screen.getByRole('region', { name: 'Valuation' });
    expect(within(val).getByText('Expensive')).toBeTruthy();
    expect(within(val).getByText('31.3×')).toBeTruthy();
    expect(within(val).getByText('Peers 22.0×')).toBeTruthy();
    expect(within(val).getByText('₹2,500 Cr')).toBeTruthy();
    expect(within(val).getAllByText('—').length).toBeGreaterThan(0);                                          // P/B not available: a dash, never 0
    const growth = screen.getByRole('region', { name: 'Growth' });
    expect(within(growth).getByText('+20.0%')).toBeTruthy();
    expect(within(growth).getByText('-120.0%')).toBeTruthy();
    const price = screen.getByRole('region', { name: 'Price trend' });
    expect(within(price).getByText('+5.3%')).toBeTruthy();                                                     // 100 vs a 95 average
    expect(within(price).getByText('-9.1%')).toBeTruthy();                                                     // 100 vs a 110 average
    expect(within(price).getByText('Overbought')).toBeTruthy();
    expect(within(price).getByRole('img', { name: /52-week range ₹80.* to ₹125.*; the price is 44% of the way up/ })).toBeTruthy();
    const own = screen.getByRole('region', { name: 'Who owns it' });
    expect(within(own).getByText('52.5%')).toBeTruthy();
    expect(within(own).getByText('+2.50 pts in the quarter')).toBeTruthy();
    expect(within(screen.getByRole('region', { name: 'In the news' })).getByText('Test Ltd wins an order')).toBeTruthy();
    expect(within(screen.getByRole('region', { name: 'Going for it' })).getByText('ROE: 21.0 %')).toBeTruthy();
    expect(within(screen.getByRole('region', { name: 'Watch out for' })).getByText('Debt rose sharply')).toBeTruthy();
    expect(screen.getByText('1 gap in the data behind this page')).toBeTruthy();                              // repeated reasons are counted once
    expect(screen.getByText(/Decision support, not investment advice/)).toBeTruthy();
  });
});

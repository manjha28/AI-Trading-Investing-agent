import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { clearIposCache, IposPage, times, rupees } from './Ipos';

const mockApi = vi.hoisted(() => vi.fn());
vi.mock('../api', () => ({ apiRequest: mockApi }));
afterEach(() => { cleanup(); mockApi.mockReset(); clearIposCache(); });

// TEST DATA: hand-made responses shaped like GET /ipos and GET /ipos/{id}. The company and every number are made up.
const subscription = { taken_at: '2026-12-12T09:30:00+00:00', source: 'nse_live', is_final: false,
  categories: { qib: { times: 45 }, nii: { times: 20 }, retail: { times: 8 }, total: { times: 21.09 } } };
const openIssue = {
  id: 'b1d8a6f0-0000-4000-8000-000000000001', symbol: 'TESTCO', company_name: 'Testco Fixture Limited', status: 'open', board: 'mainboard',
  open_date: '2026-12-10', close_date: '2026-12-12', listing_date: null, price_low: '200', price_high: '210', issue_price: null, lot_size: 70, size_cr: '737.1', anchor_cr: null,
  subscription, flag_counts: { red: 1, amber: 0, good: 1 }, top_flags: [{ level: 'red', code: 'loss_latest', text: 'Loss in the latest full year.', page: 3 }],
  verdict: { model_state: 'learning', as_of: subscription.taken_at, early: false, held_reason: null, p_higher: 0.81, expected_gain_pct: 24.5,
    rule: { passes: true, text: 'Simple rule (QIB at least 10x and total at least 5x): passes' },
    decision: { verdict: 'apply_small', allotment_chance: 0.125, expected_value: '450', reasons: ['Demand is strong (81%), but the document has 1 red flag.'] }, lot_value: '14700' },
  outcome: null,
};
const base = {
  groups: { open: [openIssue], upcoming: [], drhp_filed: [], listed: [{ ...openIssue, id: 'b1d8a6f0-0000-4000-8000-000000000002', symbol: 'OLDFIX', status: 'listed', issue_price: '100', verdict: null,
    outcome: { gain_open_pct: 20, gain_close_pct: 25, withdrawn: false, day30_close: null, listing_close: '125' } }] },
  model: { state: 'learning', reason: null, validation: { passed: false, reason: 'Every test year needs enough listed issues to test.',
    years: [{ year: 2024, status: 'tested', train_rows: 300, test_rows: 60, auc: 0.74, rule_auc: 0.69, apply_picks: 20, apply_hit_rate: 0.85, apply_mean_gain_pct: 31.2, all_mean_gain_pct: 14.1, passed: true },
      { year: 2025, status: 'too_few', train_rows: 360, test_rows: 8 }] } },
  sources: { nse_enabled: true, last_bid_reading: '2026-12-12T09:30:00+00:00', ai_reader: true },
  disclaimer: 'IPO research. Decision support, not investment advice. Applying for an issue is your own decision.',
};

describe('IPOs page', () => {
  it('formats missing numbers as a dash, never zero', () => {
    expect(times(null)).toBe('—');
    expect(times(45)).toBe('45.00x');
    expect(rupees(null)).toBe('—');
  });

  it('shows an open issue with its verdict marked for reading only, its bids and its flags', async () => {
    mockApi.mockResolvedValue(base);
    render(<IposPage />);
    const card = await screen.findByRole('article', { name: 'TESTCO IPO' });
    expect(within(card).getByText('Apply small')).toBeTruthy();
    expect(within(card).getByText('For reading only')).toBeTruthy();
    expect(within(card).getByText('81%')).toBeTruthy();
    expect(within(card).getByText('13%')).toBeTruthy();                 // retail allotment chance 0.125
    expect(within(card).getByText('45.00x')).toBeTruthy();
    expect(within(card).getByText('Loss in the latest full year.')).toBeTruthy();
    expect(within(card).getByText('Anchor').nextSibling?.textContent).toBe('—');
    expect(card.className).toContain('ipo-card-small');                    // amber top edge for Apply small, as in the mock
    expect(within(card).getByText('1 red flag').className).toContain('ipo-pill-red');
    expect(screen.getByText('No verdict yet').previousSibling?.textContent).toBe('0');
    expect(screen.getByText(/Verdicts below are for reading only/)).toBeTruthy();
    expect(screen.getByText(/Decision support, not investment advice/)).toBeTruthy();
  });

  it('holds the verdict with the reason when the bids are stale', async () => {
    mockApi.mockResolvedValue({ ...base, groups: { ...base.groups, open: [{ ...openIssue, verdict: { ...openIssue.verdict, held_reason: 'Bids were last read at 12 Dec 15:00 IST, more than 90 minutes ago.', decision: null } }] } });
    render(<IposPage />);
    expect(await screen.findByText(/more than 90 minutes ago/)).toBeTruthy();
    const card = screen.getByRole('article', { name: 'TESTCO IPO' });
    expect(within(card).queryByText('Apply small')).toBeNull();
    expect(card.className).not.toContain('ipo-card-small');
  });

  it('lists the track record and the yearly tests', async () => {
    mockApi.mockResolvedValue(base);
    render(<IposPage />);
    await screen.findByRole('article', { name: 'TESTCO IPO' });
    fireEvent.click(screen.getByRole('tab', { name: /Track record/ }));
    expect(screen.getByRole('table', { name: 'Track record' }).textContent).toContain('+25.0%');
    fireEvent.click(screen.getByRole('tab', { name: /Model/ }));
    const years = screen.getByRole('table', { name: 'Test years' });
    expect(years.textContent).toContain('0.74');
    expect(years.textContent).toContain('Too few issues to test');
  });

  it('opens the full analysis with checked key points', async () => {
    mockApi.mockImplementation((path: string) => Promise.resolve(path === '/ipos' ? base : {
      ...openIssue, by_day: [], timeline: [{ what: 'Bidding opens', date: '2026-12-10' }], documents: [{ kind: 'rhp', url: 'https://nsearchives.nseindia.com/test-fixture.pdf', status: 'read', pages: 400, error: null }],
      analysis: { document_kind: 'rhp', built_at: '2026-12-09T15:00:00+00:00', ai_model: 'test-model', flags: openIssue.top_flags, facts: { derived: { revenue_cagr_pct: 41.4 } },
        key_points: [{ id: 'customer_concentration', question: 'Do the top ten customers account for more than half of revenue?', answer: 'yes', summary: 'Top ten customers are most of revenue.',
          quote: 'top ten customers, who contributed 62.5% of our revenue', page: 4 }] },
      similar: [{ symbol: 'PASTFIX', company_name: 'Pastfix Limited', listing_date: '2024-03-01', qib: 40, total: 20, gain_close_pct: 12.5, sector: 'Financial Services', match: 'sector_and_demand' },
        { symbol: 'OTHERFIX', company_name: 'Otherfix Limited', listing_date: '2023-03-01', qib: 44, total: 22, gain_close_pct: -3, sector: 'Capital Goods', match: 'demand' }],
      sector: { sector: 'Financial Services', industry: null, basis: 'peers', peers: ['PEERFIX'] }, disclaimer: base.disclaimer,
    }));
    render(<IposPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Open full analysis' }));
    expect(await screen.findByText(/top ten customers, who contributed 62.5%/)).toBeTruthy();
    expect(screen.getByRole('region', { name: 'Full analysis' })).toBeTruthy();       // shown on the page under the cards, not in a side panel
    expect(screen.getByText(/Same sector \(Financial Services\) first/)).toBeTruthy();
    expect(within(screen.getByRole('table', { name: 'Similar past issues' })).getByText('other sector')).toBeTruthy();
    expect(screen.getByText('41.4%')).toBeTruthy();
    expect(screen.getByText('Return on net worth').nextSibling?.textContent).toBe('—');
  });

  it('leaves out listing days priced after a split and says so, and warns when the IPO watch is off', async () => {
    const adjusted = { ...base.groups.listed[0], id: 'b1d8a6f0-0000-4000-8000-000000000003', symbol: 'SPLITFIX',
      outcome: { gain_open_pct: null, gain_close_pct: null, withdrawn: false, day30_close: null, listing_close: null,
        note: 'The stored daily prices for this stock are adjusted for a later split or bonus, so its listing day is not shown.' } };
    mockApi.mockResolvedValue({ ...base, groups: { ...base.groups, listed: [...base.groups.listed, adjusted] }, sources: { ...base.sources, watch_enabled: false },
      totals: { drhp_filed: 450, listed: 2 } });
    render(<IposPage />);
    await screen.findByRole('article', { name: 'TESTCO IPO' });
    expect(screen.getByText(/IPO watch is switched off/)).toBeTruthy();
    expect(screen.getByRole('tab', { name: /DRHP filed/ }).textContent).toContain('450');
    fireEvent.click(screen.getByRole('tab', { name: /Track record/ }));
    expect(screen.getByText(/1 of 1 listed above/)).toBeTruthy();
    expect(screen.getByText(/1 listing day is not shown/)).toBeTruthy();
  });

  it('says so when no issue is open', async () => {
    mockApi.mockResolvedValue({ ...base, groups: { open: [], upcoming: [], drhp_filed: [], listed: [] }, model: { state: 'not_trained', reason: 'No model file yet.', validation: null } });
    render(<IposPage />);
    expect(await screen.findByText('No mainboard issue is open for bidding right now.')).toBeTruthy();
    expect(screen.getByText('Model not trained')).toBeTruthy();
  });
});

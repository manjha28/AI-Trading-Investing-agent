import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { clearIposCache, IposPage, times, rupees, ProjectionLine, QualityBlock, VerdictBlock, WeightChart, allotmentText, Results, ReadingLine, periodLabel, ForwardPanel, VerdictTrackPanel } from './Ipos';

const mockApi = vi.hoisted(() => vi.fn());
vi.mock('../api', () => ({ apiRequest: mockApi }));
afterEach(() => { cleanup(); mockApi.mockReset(); clearIposCache(); });

// TEST DATA: hand-made responses shaped like GET /ipos and GET /ipos/{id}. The company and every number are made up.
const subscription = { taken_at: '2026-12-12T09:30:00+00:00', source: 'nse_live', is_final: false,
  categories: { qib: { times: 45 }, nii: { times: 20 }, retail: { times: 8 }, total: { times: 21.09 } } };
const openIssue = {
  id: 'b1d8a6f0-0000-4000-8000-000000000001', symbol: 'TESTCO', company_name: 'Testco Fixture Limited', status: 'open', board: 'mainboard',
  open_date: '2099-12-10', close_date: '2099-12-12', listing_date: null, price_low: '200', price_high: '210', issue_price: null, lot_size: 70, size_cr: '737.1', anchor_cr: null,
  subscription, flag_counts: { red: 1, amber: 0, good: 1 }, top_flags: [{ level: 'red', code: 'loss_latest', text: 'Loss in the latest full year.', page: 3 }],
  verdict: { model_state: 'learning', as_of: subscription.taken_at, early: false, held_reason: null, p_higher: 0.81, expected_gain_pct: 24.5,
    rule: { passes: true, text: 'Simple rule (QIB at least 10x and total at least 5x): passes' },
    decision: { verdict: 'apply_small', allotment_chance: 0.125, expected_value: null, reasons: ['Apply small: the layers add up to +1 (Apply small from +1, Apply from +3).'] }, lot_value: '14700',
    score: 1, score_range: [-7, 5], thresholds: { apply_small: 1, apply: 3 },
    layers: [
      { key: 'demand', label: 'Demand (category bids)', points: 2, counted: true, reading: 2, min: -2, max: 2, full_min: -2, full_max: 2, text: 'Strong demand: QIB 45.00x, NII 20.00x, retail 8.00x, total 21.09x.' },
      { key: 'document', label: 'Offer document', points: -1, counted: true, reading: -1, min: -2, max: 1, full_min: -2, full_max: 1, text: '1 red, 0 amber, 1 good in the red herring prospectus: Loss in the latest full year.' },
      { key: 'issue', label: 'The issue', points: null, counted: false, reading: null, min: -1, max: 0, full_min: -1, full_max: 0, text: 'How much is new money is not known yet.' },
      { key: 'market', label: 'Market mood', points: 0, counted: true, reading: 0, min: -1, max: 1, full_min: -1, full_max: 1, text: 'The last 10 listings closed +8.0% on average on their first day.' },
      { key: 'model', label: 'Trained model', points: 0, counted: false, reading: 1, min: -1, max: 1, full_min: -1, full_max: 1, text: 'Chance of listing higher 81%. Learning mode: shown and not counted.' },
    ] },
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

  it('shows an open issue with its layered verdict, the model shown but not counted, its bids and its flags', async () => {
    mockApi.mockResolvedValue(base);
    render(<IposPage />);
    const card = await screen.findByRole('article', { name: 'TESTCO IPO' });
    expect(within(card).getAllByText('Apply small').length).toBeGreaterThan(0);
    const weights = within(card).getByRole('region', { name: 'How the verdict is weighted' });
    expect(within(weights).getByLabelText(/^Offer document: -1 \(can give -2 to \+1\)$/)).toBeTruthy();
    expect(within(weights).getByLabelText(/^Trained model: would give \+1, not counted/)).toBeTruthy();
    expect(within(weights).getByLabelText(/^The issue: not judged yet/)).toBeTruthy();
    expect(within(weights).getByLabelText(/Total \+1 on a scale of -7 to \+5\. Apply small from \+1, Apply from \+3/)).toBeTruthy();
    expect(within(card).getByText('+1 pts')).toBeTruthy();
    expect(within(card).getByText('81%')).toBeTruthy();
    expect(within(card).getByText('about 1 in 8')).toBeTruthy();         // retail allotment chance 0.125
    expect(within(card).getByText('45.00x')).toBeTruthy();
    expect(within(card).getByText('Lot 70')).toBeTruthy();
    expect(within(card).getByText(/Total 21.09x/)).toBeTruthy();
    expect(within(card).getByText('Loss in the latest full year.')).toBeTruthy();
    expect(card.className).toContain('ipo-card-small');                    // amber top edge for Apply small, as in the mock
    expect(within(card).getByText('1 red flag').className).toContain('ipo-pill-red');
    expect(screen.getByText('No verdict yet').previousSibling?.textContent).toBe('0');
    expect(screen.getByText(/shown but not counted until it passes its yearly tests/)).toBeTruthy();
    expect(screen.getByText(/Decision support, not investment advice/)).toBeTruthy();
  });

  it('holds the verdict with the reason when the bids are stale', async () => {
    mockApi.mockResolvedValue({ ...base, groups: { ...base.groups, open: [{ ...openIssue, verdict: { ...openIssue.verdict, held_reason: 'Bids were last read at 12 Dec 15:00 IST, more than 90 minutes ago.', decision: null } }] } });
    render(<IposPage />);
    expect(await screen.findByText(/more than 90 minutes ago/)).toBeTruthy();
    const card = screen.getByRole('article', { name: 'TESTCO IPO' });
    expect(within(card).queryByRole('region', { name: 'How the verdict is weighted' })).toBeTruthy();   // the layers still show, with no verdict on them
    expect(within(card).queryByText('+1 pts')).toBeNull();
    expect(card.className).not.toContain('ipo-card-small');
  });

  it('puts issues whose bidding has closed in their own tab until they list', async () => {
    const closedIssue = { ...openIssue, id: 'b1d8a6f0-0000-4000-8000-000000000009', symbol: 'SHUTFIX', open_date: '2026-01-05', close_date: '2026-01-07', status: 'closed' };
    mockApi.mockResolvedValue({ ...base, groups: { ...base.groups, open: [openIssue, closedIssue] } });
    render(<IposPage />);
    await screen.findByRole('article', { name: 'TESTCO IPO' });
    expect(screen.queryByRole('article', { name: 'SHUTFIX IPO' })).toBeNull();
    expect(screen.getByRole('tab', { name: /Open now/ }).textContent).toContain('1');
    expect(screen.getByText('Next bidding close').previousSibling?.textContent).toBe('12 Dec 2099');   // a closed issue's past date is not the next close
    fireEvent.click(screen.getByRole('tab', { name: /Closed, not listed/ }));
    const closed = screen.getByRole('region', { name: 'Bidding closed, waiting to list' });
    expect(within(closed).getByRole('article', { name: 'SHUTFIX IPO' })).toBeTruthy();
    expect(screen.queryByRole('article', { name: 'TESTCO IPO' })).toBeNull();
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
      ...openIssue, by_day: [{ day: '2026-12-10', categories: { qib: { times: 0.5 }, total: { times: 0.4 } } }, { day: '2026-12-11', categories: { qib: { times: 1.2 }, total: { times: 0.9 } } }],
      timeline: [{ what: 'Bidding opens', date: '2026-12-10' }], documents: [{ kind: 'rhp', url: 'https://nsearchives.nseindia.com/test-fixture.pdf', status: 'read', pages: 400, error: null }],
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
    expect(screen.getByRole('heading', { name: 'Red flags (1)' })).toBeTruthy();       // points sit under a heading per level
    const days = screen.getByRole('table', { name: 'Bids by day' });                    // hover reads the figure and the move from the day before
    expect(within(days).getAllByRole('cell').map((c) => c.getAttribute('data-tip'))).toContain('QIB on 11 Dec: 1.20x (up 0.70x from 10 Dec)');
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

  it('opens the last 10 listings from the tile and shows each one with its bids and listing-day prices', async () => {
    const listed = { ...base.groups.listed[0], listing_date: '2026-12-05', issue_price: '100', bid_source: 'nse',
      outcome: { gain_open_pct: 20, gain_close_pct: 25, withdrawn: false, day30_close: '130', listing_open: '120', listing_close: '125', checked: true,
        last_close: '142.5', last_close_date: '2026-12-11', gain_last_pct: 42.5 },
      verdict_record: { verdict: 'apply', source: 'live', score: 3, right: true, made_at: '2026-12-02T15:00', actual_gain_close_pct: 25 } };
    const unchecked = { ...listed, id: 'b1d8a6f0-0000-4000-8000-000000000004', symbol: 'ADJFIX', listing_date: '2026-11-20',
      outcome: { gain_open_pct: null, gain_close_pct: null, withdrawn: false, day30_close: null, listing_open: null, listing_close: null, checked: false },
      verdict_record: { verdict: 'skip', source: 'rebuilt', score: -1, right: null, made_at: '2026-12-15T15:00', actual_gain_close_pct: null } };
    mockApi.mockResolvedValue({ ...base, groups: { ...base.groups, listed: [listed, unchecked] } });
    render(<IposPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Last 10 listings: see each one' }));
    const table = screen.getByRole('table', { name: 'Last listings' });
    const row = within(table).getByText('OLDFIX').closest('tr')!;
    expect(row.textContent).toContain('45.00x');
    expect(row.textContent).toContain('+25.0%');
    expect(row.textContent).toContain('+30.0%');
    expect(row.textContent).toContain('+42.5%');                      // gain to the last close
    expect(row.textContent).toContain('Apply right');
    const adj = within(table).getByText('ADJFIX').closest('tr')!.textContent!;
    expect(adj).toContain('—');
    expect(adj).toContain('Skip* (not scored yet)');
    expect(screen.getByText('Our verdict right').closest('.ipo-tile')!.textContent).toContain('1 of 1');   // among those scored
    expect(screen.getByText(/Worked out afterwards for an issue that listed before verdicts were kept/)).toBeTruthy();
    expect(screen.getByText(/not yet checked against NSE's prices for its listing day/)).toBeTruthy();
  });

  it('says when the last listings stored are years old, and keeps them out of the tile average', async () => {
    const ago = (days: number) => new Date(Date.now() - days * 86400 * 1000).toISOString().slice(0, 10);
    const fresh = { ...base.groups.listed[0], listing_date: ago(3), outcome: { gain_open_pct: null, gain_close_pct: null, withdrawn: false, day30_close: null, listing_close: null } };
    const old = { ...base.groups.listed[0], id: 'b1d8a6f0-0000-4000-8000-000000000009', symbol: 'STALEFIX', listing_date: '2023-01-12',
      outcome: { gain_open_pct: -5, gain_close_pct: -9, withdrawn: false, day30_close: null, listing_close: '91' } };
    mockApi.mockResolvedValue({ ...base, groups: { ...base.groups, listed: [fresh, old] } });
    render(<IposPage />);
    const tile = await screen.findByRole('button', { name: 'Last 10 listings: see each one' });
    expect(tile.textContent).toContain('none from the past year is checked');
    expect(tile.textContent).not.toContain('-9.0%');
    fireEvent.click(tile);
    expect(screen.getByText(/Only 1 of these listed in the past year\. No listing between 12 Jan 2023 and/)).toBeTruthy();
  });

  it('lists issues opening in the next ten days and says how many open later', async () => {
    mockApi.mockResolvedValue({ ...base, groups: { ...base.groups, upcoming: [{ ...openIssue, id: 'b1d8a6f0-0000-4000-8000-000000000007', symbol: 'SOONFIX', status: 'upcoming', subscription: null, verdict: null }] }, totals: { upcoming_days: 10, upcoming_later: 3 } });
    render(<IposPage />);
    await screen.findByRole('article', { name: 'TESTCO IPO' });
    fireEvent.click(screen.getByRole('tab', { name: /Upcoming/ }));
    expect(screen.getByText('Opening in the next 10 days')).toBeTruthy();
    expect(screen.getByText(/3 more on NSE's list open later/)).toBeTruthy();
  });

  it('shows NSE SME issues on their own tab: live ones as cards without Apply or Skip, upcoming ones as a list', async () => {
    const held = { ...openIssue.verdict, held_reason: 'SME issue: the bids and the offer document points are shown, but there is no Apply or Skip.', decision: null, score: null };
    const live = { ...openIssue, id: 'b1d8a6f0-0000-4000-8000-000000000005', symbol: 'SMEFIX', board: 'sme', verdict: held };
    const soon = { ...openIssue, id: 'b1d8a6f0-0000-4000-8000-000000000008', symbol: 'SMESOON', board: 'sme', status: 'upcoming', subscription: null, verdict: null };
    mockApi.mockResolvedValue({ ...base, groups: { ...base.groups, sme: [live, soon] } });
    render(<IposPage />);
    await screen.findByRole('article', { name: 'TESTCO IPO' });
    fireEvent.click(screen.getByRole('tab', { name: /SME/ }));
    const card = screen.getByRole('article', { name: 'SMEFIX IPO' });
    expect(within(card).getByText('NSE SME')).toBeTruthy();
    expect(within(card).getByText(/no Apply or Skip/)).toBeTruthy();
    expect(screen.getByText('SMESOON')).toBeTruthy();
  });

  it('says where an unread offer document stands: queued, or why it could not be read and when it is tried again', async () => {
    const queued = { ...openIssue, flag_counts: null, top_flags: [], document: { state: 'queued', kind: 'rhp', place: 1 } };
    const failed = { ...openIssue, id: 'b1d8a6f0-0000-4000-8000-000000000006', symbol: 'FAILFIX', flag_counts: null, top_flags: [],
      document: { state: 'failed', kind: 'rhp', reason: 'TimeoutError: read timed out', retry_after: '2026-12-14T00:00+00:00' } };
    mockApi.mockResolvedValue({ ...base, groups: { ...base.groups, open: [queued, failed] } });
    render(<IposPage />);
    const first = await screen.findByRole('article', { name: 'TESTCO IPO' });
    expect(within(first).getByText('Red herring prospectus queued: next to read')).toBeTruthy();
    const second = screen.getByRole('article', { name: 'FAILFIX IPO' });
    expect(within(second).getByText(/Could not read the red herring prospectus \(TimeoutError: read timed out\)\. Trying again after/)).toBeTruthy();
  });

  it('says so when no issue is open', async () => {
    mockApi.mockResolvedValue({ ...base, groups: { open: [], upcoming: [], drhp_filed: [], listed: [] }, model: { state: 'not_trained', reason: 'No model file yet.', validation: null } });
    render(<IposPage />);
    expect(await screen.findByText('No mainboard issue is taking bids right now.')).toBeTruthy();
    expect(screen.getByText('Model not trained')).toBeTruthy();
  });
});

// TEST DATA: hand-made quality scores, projections and an early verdict; every number is made up.
describe('day weighting and business quality', () => {
  it('shows the business quality parts, with a dash for a part that was not read', () => {
    const q = { score: 74, band: 'strong' as const, known_points: 85, document_kind: 'rhp', reason: null,
      parts: [{ key: 'growth', label: 'Growth', points: 18, max: 20, text: 'Revenue grew 24% a year.', page: 41 },
        { key: 'governance', label: 'Governance', points: null, max: 10, text: 'Not read yet.', page: null }] };
    render(<QualityBlock q={q} full />);
    expect(screen.getByText('74/100')).toBeTruthy();
    const parts = screen.getByLabelText('How the business quality score is built');
    expect(within(parts).getByText('18/20')).toBeTruthy();
    expect(within(parts).getByText('—')).toBeTruthy();
    expect(screen.getByText(/85 of 100 points/)).toBeTruthy();
  });

  it('says why a quality score is missing instead of showing a number', () => {
    render(<QualityBlock q={{ score: null, band: null, parts: [], known_points: 20, document_kind: 'drhp', reason: 'Growth and profit are both needed.' }} full />);
    expect(screen.getByText(/not scored\. Growth and profit are both needed\./)).toBeTruthy();
  });

  it('shows the projected close for an early reading, or why there is none', () => {
    const { rerender } = render(<ProjectionLine p={{ available: true, days_left: 2, pool: 40, neighbours: 10,
      final: { qib: { median: 60, low: 20, high: 120 }, total: { median: 25, low: 9, high: 48 } } }} />);
    expect(screen.getByLabelText('Projected close').textContent).toContain('QIB near 60.00x (20.00x to 120x)');
    expect(screen.getByLabelText('Projected close').textContent).toContain('2 bidding days left');
    rerender(<ProjectionLine p={{ available: false, days_left: 2, pool: 3, reason: '3 past issues have a stored reading with 2 bidding days left; the projection needs 15.' }} />);
    expect(screen.getByLabelText('Projected close').textContent).toContain('Projected close: not yet. 3 past issues');
  });

  it('marks an early verdict with its bidding day and the aim', () => {
    const v = { model_state: 'learning', as_of: subscription.taken_at, early: true, held_reason: null, p_higher: null, expected_gain_pct: null, rule: null,
      decision: { verdict: 'apply', allotment_chance: null, expected_value: null, reasons: [], aim: { key: 'hold' as const, text: 'Quality 74/100: worth holding after listing.' } },
      lot_value: null, score: 3, score_range: [-7, 5], layers: [], bid_phase: { day: 1, days: 3, days_left: 2, closing: false, label: 'Day 1 of 3' }, projection: null };
    render(<VerdictBlock v={v as unknown as Parameters<typeof VerdictBlock>[0]["v"]} big />);
    expect(screen.getByText('Apply: one lot, to hold after listing')).toBeTruthy();
    expect(screen.getByText('Day 1 of 3 · early')).toBeTruthy();
    expect(screen.getByText('to hold')).toBeTruthy();
    expect(screen.getByText('Quality 74/100: worth holding after listing.')).toBeTruthy();
  });
});

describe('how the verdict is weighted', () => {
  it('says how far early bids can move the total now and in full from 3 PM on the last day', () => {
    const v = { ...openIssue.verdict, early: true, score: 1, bid_phase: { day: 2, days: 3, days_left: 1, closing: false, label: 'Day 2 of 3' },
      layers: [{ key: 'demand', label: 'Demand (category bids)', points: 1, counted: true, reading: 1, min: 0, max: 1, full_min: -2, full_max: 2, text: 'Day 2 of 3: early.' }] };
    render(<WeightChart v={v as unknown as Parameters<typeof WeightChart>[0]["v"]} full />);
    expect(screen.getByText(/Day 2 of 3: bids can give 0 to \+1 now\. From 3 PM on the last bidding day they count in full, -2 to \+2\./)).toBeTruthy();
    expect(screen.getByLabelText(/^Demand \(bids\): \+1 \(can give -2 to \+2, 0 to \+1 for now\)$/)).toBeTruthy();
    expect(screen.getByText('Day 2 of 3: early.')).toBeTruthy();                // the full view gives each layer's reason
  });

  it('draws layers from an older API reply that has no ranges, and words the allotment chance as in the mock', () => {
    const v = { ...openIssue.verdict, thresholds: undefined, layers: [{ key: 'issue', label: 'The issue', points: -1, counted: true, text: 'Mostly a sale.' }] };
    render(<WeightChart v={v as unknown as Parameters<typeof WeightChart>[0]["v"]} />);
    expect(screen.getByLabelText(/^The issue: -1 \(can give -1 to 0\)$/)).toBeTruthy();
    expect(allotmentText(0.125)).toBe('about 1 in 8');
    expect(allotmentText(0.99)).toBe('almost certain');
    expect(allotmentText(null)).toBe('—');
  });
});

describe('restated results and reading line', () => {
  it('shows every row read, part years labelled, and names the rows that were not read instead of a row of dashes', () => {
    // TEST FIXTURE: made-up figures
    const fin = { revenue: { values: { stub: '912', FY2025: '1023', FY2026: '1456' }, page: 11 }, pat: { values: { stub: '81', FY2025: '-30', FY2026: '120' }, page: 11 } };
    render(<Results fin={fin} />);
    expect(screen.getByText('Part year')).toBeTruthy();
    expect(screen.queryByText('Net worth')).toBeNull();
    expect(screen.getByText(/no figure passed the checks against the page: Total income, EBITDA, Net worth/)).toBeTruthy();
    expect(screen.getByText('Profit after tax')).toBeTruthy();
    expect(periodLabel('stub_2')).toBe('Earlier part year');
  });
  it('explains how the questions came out', () => {
    render(<ReadingLine r={{ ai: true, asked: 22, checked: 9, unchecked: 2, not_stated: 10, no_chapter: 1, failed: 0 }} />);
    expect(screen.getByText(/9 of 22 questions answered and checked on the page; 10 not stated in the document; 2 left out/)).toBeTruthy();
  });
});

describe('DocumentSummary', () => {
  // TEST DATA: a made-up reading of a made-up company.
  const s = {
    kind: 'rhp', pages: 412, built_at: '2026-12-13T12:00:00+00:00', reader: 'ipo-reader-0.4.0', rereading: false,
    business: { text: 'Makes fixture widgets for test customers.', page: 140 }, objects: { text: 'Repay ₹200 crore of loans.', page: 95 },
    top_risks: { text: 'Depends on ten customers.', page: 31 }, promoter_holding: null,
    latest_year: 'FY2026', figures: { revenue: { value: '1093.71', page: 22, unit: 'crore', by: 'gemini' as const }, pat: { value: '71.36', page: 22, unit: 'crore', by: 'gemini' as const } },
    revenue_cagr_pct: 35.1, revenue_cagr_years: 2, pat_margin_pct: 6.5, roe_pct: 19.3, debt_to_net_worth: 0.36, issue_pe: 36.2,
    peer_pe_median: 48.5, peers_with_pe: 2, peers: [{ name: 'Alpha Peer Fixture', pe: '41.2', page: 120 }, { name: 'Beta Peer Fixture', pe: '55.8', page: 120 }],
    figures_checked: 14,
  };
  it('shows what the document says, each figure with its page, and the peers', async () => {
    const { DocumentSummary } = await import('./Ipos');
    render(<DocumentSummary s={s} full />);
    const box = screen.getByRole('region', { name: 'From the offer document' });
    expect(within(box).getByText('From the red herring prospectus')).toBeTruthy();
    expect(within(box).getByText(/412 pages read .* 14 figures checked on their page/)).toBeTruthy();
    expect(within(box).getByText('Makes fixture widgets for test customers.')).toBeTruthy();
    expect(within(box).getByText('₹1,094 cr')).toBeTruthy();
    expect(within(box).getAllByText('p. 22 ✓').length).toBe(2);
    expect(within(box).getByText(/Issue P\/E 36.2 against a median of 48.5 for 2 listed peers .*priced below its peers/)).toBeTruthy();
    expect(within(box).getByRole('table', { name: 'Listed peers in the offer document' })).toBeTruthy();
  });
  it('says when the document is being read again', async () => {
    const { DocumentSummary } = await import('./Ipos');
    render(<DocumentSummary s={{ ...s, rereading: true, figures: {} }} />);
    expect(screen.getByRole('status').textContent).toContain('Being read again');
    expect(screen.getByText('The results table was not read from this document yet.')).toBeTruthy();
  });
});

describe('InvestorNotes', () => {
  // TEST DATA: made-up notes of a made-up lender.
  const n = {
    version: 'ipo-notes-1',
    valuation: [{ key: 'pb', text: 'Price to book at the upper band: 2.25x (₹180 over net asset value ₹80 per share as on September 30, 2026); listed peers average 3.4x.', page: 6 }],
    points: [{ level: 'red' as const, key: 'guarantee_losses', text: 'Losses paid on default guarantees were ₹150 cr in FY26, more than that year\'s profit of ₹120 cr.', page: 4 },
      { level: 'info' as const, key: 'no_promoter', text: 'The company has no identifiable promoter; no shares are locked in as promoter\'s contribution.', page: 5,
        means: 'No promoter shares are locked in after listing.' }],
    sellers: [{ name: 'Sample Ventures Fixture', shares: 8000000, avg_cost: '10.7', page: 5 }],
    kpis: [{ label: 'Gross stage 3 loans ratio', unit: '%', page: 7, values: [{ period: '2026-09', label: 'Sep 2026', value: '1.8' }, { period: 'FY2026', label: 'FY26', value: '1.5' }] },
      { label: 'Total Assets Under Management', unit: 'cr', page: 7, values: [{ period: '2026-09', label: 'Sep 2026', value: '5000' }, { period: 'FY2026', label: 'FY26', value: '4000' }] }],
    litigation: { page: 8, rows: [{ who: 'Against our Material Subsidiary', criminal: 0, tax: 6, regulatory: 2, civil: 0, amount_cr: '7' }] },
    risks: { count: 2, first: [{ n: 1, text: 'Our business depends on one subsidiary.', page: 4 }] },
  };
  it('shows the price check, points, sellers, key figures and litigation with their pages', async () => {
    const { InvestorNotes } = await import('./Ipos');
    render(<InvestorNotes n={n} />);
    const box = screen.getByRole('region', { name: 'Investor notes' });
    expect(within(box).getByText(/Price to book at the upper band: 2.25x/)).toBeTruthy();
    expect(within(box).getByText('1 red, amber and good point from these notes is counted in the flags above.')).toBeTruthy();
    expect(within(box).getByLabelText('note')).toBeTruthy();
    expect(within(box).getByText('What it means: No promoter shares are locked in after listing.')).toBeTruthy();
    expect(within(box).queryByLabelText('red point')).toBeNull();
    expect(within(box).getByRole('table', { name: "Selling shareholders' average cost" }).textContent).toContain('80,00,000');
    const kpi = within(box).getByRole('table', { name: 'Key performance indicators' });
    expect(kpi.textContent).toContain('Sep 2026');
    expect(kpi.textContent).toContain('1.8%');
    expect(kpi.textContent).toContain('₹5,000 cr');
    expect(within(box).getByRole('table', { name: 'Outstanding litigation' }).textContent).toContain('Against our Material Subsidiary');
    expect(within(box).getByText(/Risks in the order the document puts them \(2\)/)).toBeTruthy();
  });
  it('says no one is selling when the whole issue is new shares', async () => {
    const { InvestorNotes } = await import('./Ipos');
    render(<InvestorNotes n={{ ...n, sellers: [], fresh_only: true }} />);
    const box = screen.getByRole('region', { name: 'Investor notes' });
    expect(within(box).getByText(/No one\. The whole issue is new shares/)).toBeTruthy();
    expect(within(box).queryByRole('table', { name: "Selling shareholders' average cost" })).toBeNull();
  });
  it('shows nothing without notes', async () => {
    const { InvestorNotes } = await import('./Ipos');
    const { container } = render(<InvestorNotes n={null} />);
    expect(container.textContent).toBe('');
  });

  it('shows how often each verdict was right, kept before listing apart from worked out afterwards', () => {
    const block = (a: number, ar: number, s: number, sr: number) => ({ scored: a + s, right_pct: a + s ? ((ar + sr) / (a + s)) * 100 : null,
      by_verdict: { apply: { n: a, right: ar, avg_gain_pct: a ? 18.2 : null }, apply_small: { n: 0, right: 0, avg_gain_pct: null }, skip: { n: s, right: sr, avg_gain_pct: s ? -6 : null } } });
    render(<VerdictTrackPanel t={{ all: block(5, 4, 3, 2), live: block(1, 1, 1, 1), rebuilt: block(4, 3, 2, 1), waiting: 2 }} />);
    expect(screen.getByText('8 listings scored · 2 waiting for their listing')).toBeTruthy();
    expect(screen.getByText('75%')).toBeTruthy();
    expect(screen.getByText('100%')).toBeTruthy();
    expect(screen.getByText('3 of 4')).toBeTruthy();
  });

  it('shows the ML GMP forward test as a record: calls before listing and how each listed', () => {
    render(<ForwardPanel f={{ made: 2, scored: 1, min_to_trust: 30, direction_right_pct: 100, avg_miss_pct: 7.5, avg_miss_rs: 15,
      recent: [{ symbol: 'GMPFIX', company_name: 'Gmpfix Ltd', made_at: '2026-12-11T15:00:00+00:00', model_state: 'learning', issue_price: 200, gmp_rs: 25, expected_gain_pct: 12.5, p_higher: 0.8,
        actual_gain_close_pct: 5, actual_gain_open_pct: 8, actual_rs: 10 },
      { symbol: 'NEWFIX', company_name: 'Newfix Ltd', made_at: '2026-12-12T15:00:00+00:00', model_state: 'learning', issue_price: 100, gmp_rs: -3, expected_gain_pct: -3, p_higher: 0.4,
        actual_gain_close_pct: null, actual_gain_open_pct: null, actual_rs: null }] }} />);
    expect(screen.getByText('2 calls made · 1 scored on listing')).toBeTruthy();
    expect(screen.getByText('29 more listings before it is judged')).toBeTruthy();
    expect(screen.getByText('₹25')).toBeTruthy();
    expect(screen.getByText('not listed yet')).toBeTruthy();
  });
});

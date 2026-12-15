import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { apiRequest } from '../api';
import { Banner, Button, Chip, EmptyState, Tabs } from '../components/ui/kit';
import { formatIST } from '../lib/format';
import './ipos.css';

/* Shapes of GET /ipos and GET /ipos/{id}. Every number can be missing; a missing number shows as "—", never as zero. */
type Cat = { times?: number | null; offered?: number | null; bid?: number | null; applications?: number | null };
type Subscription = { taken_at: string; source: string; is_final: boolean; categories: Record<string, Cat> } | null;
type Flag = { level: 'red' | 'amber' | 'good'; code: string; text: string; page: number | null; means?: string | null };
type Decision = { verdict: 'apply' | 'apply_small' | 'skip' | null; allotment_chance: number | null; expected_value: string | null; reasons: string[];
  aim?: { key: 'hold' | 'listing_gain'; text: string } | null };
type BidPhase = { day: number; days: number; days_left: number; closing: boolean; label: string } | null;
type Range = { median: number; low: number; high: number };
type Projection = { available: boolean; days_left: number; pool: number; neighbours?: number; final?: Record<string, Range>; reason?: string } | null;
type QualityPart = { key: string; label: string; points: number | null; max: number; text: string; page: number | null };
export type Quality = { score: number | null; band: 'strong' | 'fair' | 'weak' | null; parts: QualityPart[]; known_points: number; document_kind: string | null; reason: string | null } | null;
type Layer = { key: string; label: string; points: number | null; counted: boolean; text: string; reading?: number | null; min?: number; max?: number; full_min?: number; full_max?: number };
type Verdict = {
  model_state: string; as_of: string | null; early: boolean | null; held_reason: string | null; p_higher: number | null; expected_gain_pct: number | null;
  rule: { passes: boolean; text: string } | null; decision: Decision | null; lot_value?: string | null;
  layers?: Layer[]; score?: number | null; score_range?: [number, number]; thresholds?: { apply_small: number; apply: number }; bid_phase?: BidPhase; projection?: Projection; quality?: Quality;
};
type Outcome = { gain_open_pct: number | null; gain_close_pct: number | null; withdrawn: boolean; day30_close: string | null; listing_close: string | null;
  listing_open?: string | null; checked?: boolean; note?: string | null; last_close?: string | null; last_close_date?: string | null; gain_last_pct?: number | null } | null;
export type VerdictRecord = { verdict: 'apply' | 'apply_small' | 'skip'; source: 'live' | 'rebuilt'; score: number | null; right: boolean | null; made_at: string;
  actual_gain_close_pct: number | null } | null;
type TrackBlock = { scored: number; right_pct: number | null; by_verdict: Record<'apply' | 'apply_small' | 'skip', { n: number; right: number; avg_gain_pct: number | null }> };
export type VerdictTrack = { all: TrackBlock; live: TrackBlock; rebuilt: TrackBlock; waiting: number };
export type IpoCard = {
  id: string; symbol: string | null; company_name: string; status: string; board: string; exchange?: string; open_date: string | null; close_date: string | null; listing_date: string | null;
  price_low: string | null; price_high: string | null; issue_price: string | null; lot_size: number | null; size_cr: string | null; anchor_cr: string | null;
  subscription: Subscription; flag_counts: Record<'red' | 'amber' | 'good', number> | null; top_flags: Flag[]; verdict: Verdict | null; outcome: Outcome;
  bid_source?: string | null; verdict_record?: VerdictRecord; document?: DocState | null; doc_summary?: DocSummary | null; sector?: { sector: string; industry?: string | null } | null;
};
type Said = { text: string; page: number | null } | null;
type Figure = { value: string; page: number | null; unit?: string | null; by: 'gemini' | 'code' | 'both'; disagreement?: string | null };
type Peer = { name: string; page?: number | null; pe?: string | null; eps_diluted?: string | null; ronw?: string | null };
export type DocSummary = {
  kind: string; pages: number | null; built_at: string; reader: string; rereading: boolean;
  business: Said; objects: Said; top_risks: Said; promoter_holding: Said;
  latest_year: string | null; figures: Record<string, Figure>;
  revenue_cagr_pct: number | null; revenue_cagr_years: number | null; pat_margin_pct: number | null; roe_pct: number | null;
  debt_to_net_worth: number | null; issue_pe: number | null; issue_pe_post?: number | null; post_issue_dilution_pct?: number | null; issue_eps?: string | null; issue_eps_page?: number | null; peer_pe_median: number | null; peers_with_pe: number; peer_pe_from?: 'stored' | 'document' | null; peers: Peer[];
  figures_checked: number; reading?: Reading; investor?: Investor | null;
};
type NotePoint = { level: 'red' | 'amber' | 'good' | 'info'; key: string; text: string; page: number | null; means?: string | null };
type KpiRow = { label: string; unit: string; page: number; values: { period: string; label: string; value: string | null }[] };
type Investor = { version: string; valuation: { key: string; text: string; page: number | null }[]; points: NotePoint[];
  sellers: { name: string; shares: number; avg_cost: string | null; page: number }[]; kpis: KpiRow[];
  litigation: { page: number; rows: Record<string, string | number | null>[]; columns?: string[] } | null; fresh_only?: boolean; risks: { first: { n: number; text: string; page: number }[]; count: number } | null };
type DocState = { state: 'none' | 'queued' | 'reading' | 'failed' | 'unavailable' | 'read_no_flags'; kind?: string; place?: number; reason?: string | null; retry_after?: string };
type YearTest = { year: number; status: string; train_rows: number; test_rows: number; auc?: number; rule_auc?: number; base_rate?: number; apply_picks?: number;
  apply_hit_rate?: number | null; apply_mean_gain_pct?: number | null; all_mean_gain_pct?: number; passed?: boolean };
type ModelCard = { state: string; reason?: string | null; version?: string; built_at?: string; rows?: number; listed_higher?: number; data_range?: { from: string; to: string } | null;
  validation: { years: YearTest[]; passed: boolean; reason: string | null } | null; weights?: { feature: string; weight: number }[] | null; forward_test?: ForwardTest | null; verdict_track?: VerdictTrack | null };
export type ForwardTest = { made: number; scored: number; min_to_trust: number; direction_right_pct: number | null; avg_miss_pct: number | null; avg_miss_rs: number | null;
  recent: { symbol: string | null; company_name: string; made_at: string; model_state: string; issue_price: number; gmp_rs: number; expected_gain_pct: number; p_higher: number;
    actual_gain_close_pct: number | null; actual_gain_open_pct: number | null; actual_rs: number | null }[] };
type PageResp = { groups: Record<'open' | 'upcoming' | 'drhp_filed' | 'listed', IpoCard[]> & { sme?: IpoCard[] }; model: ModelCard;
  sources: { nse_enabled: boolean; watch_enabled?: boolean; last_bid_reading: string | null; ai_reader: boolean }; disclaimer: string;
  totals?: { drhp_filed: number; listed: number; upcoming_later?: number; drafts_unread?: number; upcoming_days?: number; sme?: number };
  market?: { listings: number; avg_gain_pct: number | null } };
type Reading = { ai: boolean; asked: number; checked: number; unchecked: number; not_stated: number; no_chapter: number; failed: number };
type KeyPoint = { id: string; question: string; answer: string; summary: string; quote: string; page: number | null };
type Detail = IpoCard & {
  by_day: ({ day: string } & NonNullable<Subscription>)[]; timeline: { what: string; date: string }[];
  documents: { kind: string; url: string; status: string; pages: number | null; error: string | null }[];
  analysis: { document_kind: string; built_at: string; ai_model: string | null; flags: Flag[]; key_points: KeyPoint[]; reading?: Reading;
    facts: { derived?: Record<string, number | boolean | string | null>; financials?: Record<string, { values: Record<string, string>; page?: number | null }> }; changes_from_draft?: { what: string; draft: unknown; red_herring: unknown; page: number | null }[] } | null;
  similar: { symbol: string | null; company_name: string; listing_date: string | null; qib: number | null; total: number | null; gain_close_pct: number | null;
    sector?: string | null; industry?: string | null; match?: 'sector_and_demand' | 'demand' }[];
  sector?: { sector: string; industry: string | null; basis: 'listed' | 'peers'; peers: string[] } | null;
  quality?: Quality;
  doc_summary?: DocSummary | null;
  disclaimer: string;
};

const CAT_ROWS: [string, string][] = [['qib', 'QIB'], ['nii', 'NII'], ['bnii', '  bNII (above ₹10 lakh)'], ['snii', '  sNII (up to ₹10 lakh)'], ['retail', 'Retail'], ['employee', 'Employee'], ['total', 'Total']];
const VERDICT: Record<string, { label: string; tone: 'positive' | 'caution' | 'negative' }> = {
  apply: { label: 'Apply', tone: 'positive' }, apply_small: { label: 'Apply small', tone: 'caution' }, skip: { label: 'Skip', tone: 'negative' },
};
const STATE: Record<string, string> = {
  not_trained: 'Not trained yet', learning: 'Learning: did not pass its yearly tests, verdicts are for reading only', passed: 'Passed its yearly tests',
};
const FEATURE_WORDS: Record<string, string> = {
  log_qib: 'QIB demand', log_nii: 'NII demand', log_retail: 'Retail demand', log_total: 'Total demand', log_size_cr: 'Issue size', nifty_30d_pct: 'NIFTY last 30 days',
  nii_split: 'After NII split (Apr 2022)', t3_listing: 'T+3 listing era', anchor_40: 'Anchor 40% rule', doc_red: 'Red flags in document', doc_amber: 'Amber flags', doc_good: 'Good points',
  rev_cagr_pct: 'Revenue growth', loss_latest: 'Loss in latest year', issue_pe: 'Issue P/E',
  size_missing: 'Issue size not known', market_missing: 'NIFTY move not known', doc_missing: 'Offer document not read', fin_missing: 'Results not read',
};

const dash = '—';
export const times = (v: number | null | undefined) => (v === null || v === undefined || Number.isNaN(v) ? dash : `${v >= 100 ? v.toFixed(0) : v.toFixed(2)}x`);
export const rupees = (v: string | null | undefined) => (v === null || v === undefined || v === '' ? dash : `₹${Number(v).toLocaleString('en-IN', { maximumFractionDigits: 2 })}`);
const crore = (v: string | null | undefined) => (v === null || v === undefined || v === '' ? dash : `₹${Number(v).toLocaleString('en-IN', { maximumFractionDigits: 0 })} cr`);
const pct = (v: number | null | undefined, signed = false) => (v === null || v === undefined || Number.isNaN(v) ? dash : `${signed && v > 0 ? '+' : ''}${v.toFixed(1)}%`);
const day = (v: string | null | undefined) => (v ? new Date(`${v}T00:00:00`).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric' }) : dash);
const band = (i: IpoCard) => (i.issue_price ? rupees(i.issue_price) : i.price_low && i.price_high && i.price_low !== i.price_high ? `${rupees(i.price_low)} to ${rupees(i.price_high)}` : rupees(i.price_high ?? i.price_low));
const title = (i: IpoCard) => i.symbol ?? i.company_name;

let cache: PageResp | null = null;
export function clearIposCache() { cache = null; }

type Tone = 'apply' | 'small' | 'skip' | 'none';
const toneOfVerdict = (v: Verdict | null): Tone => {
  const k = v && !v.held_reason ? v.decision?.verdict : null;
  return k === 'apply' ? 'apply' : k === 'apply_small' ? 'small' : k === 'skip' ? 'skip' : 'none';
};
const todayIST = () => new Date(Date.now() + 5.5 * 3600 * 1000).toISOString().slice(0, 10);
/** Still taking bids: open, and its last bidding day is today or later. The open list also keeps issues closed in the last week until they list. */
/** The date a year before today (IST): listings older than this say nothing about today's market. */
export const yearAgoIST = () => new Date(Date.now() + 5.5 * 3600 * 1000 - 365 * 86400 * 1000).toISOString().slice(0, 10);
const biddingNow = (i: IpoCard) => i.status === 'open' && (!i.close_date || i.close_date >= todayIST());
const num = (v: string | null | undefined) => (v === null || v === undefined || v === '' || Number.isNaN(Number(v)) ? null : Number(v));
const gainTone = (v: number | null | undefined) => (v == null ? '' : v > 0 ? 'ipo-up' : v < 0 ? 'ipo-down' : '');
const barTone = (t: number) => (t < 1 ? 'ipo-weak' : t < 3 ? 'ipo-mid' : 'ipo-strong');

const signed = (n: number) => (n > 0 ? `+${n}` : String(n));

/** Ring with the verdict's total points, filled along the range the layers can give. Hidden from screen readers: the score is read from the facts below it. */
function Ring({ v, tone, size = 'md' }: { v: Verdict | null; tone: Tone; size?: 'md' | 'lg' }) {
  const score = v && !v.held_reason ? v.score ?? null : null;
  const [lo, hi] = v?.score_range ?? [-7, 5];
  const fill = score === null ? 0 : Math.round(((score - lo) / (hi - lo)) * 100);
  return (
    <div className={`ipo-ring ipo-ring-${tone} ipo-ring-${size}`} style={{ '--p': fill } as CSSProperties} aria-hidden="true">
      <b>{score === null ? dash : signed(score)}{score === null ? null : <small>pts</small>}</b>
    </div>
  );
}

export function IposPage() {
  const [data, setData] = useState<PageResp | null>(cache);
  const [error, setError] = useState<unknown>(null);
  const [tab, setTab] = useState('open');
  const [selected, setSelected] = useState<IpoCard | null>(null);
  const load = useCallback(() => { setError(null); apiRequest<PageResp>('/ipos').then((r) => { cache = r; setData(r); }).catch((e: unknown) => setError(e)); }, []);
  useEffect(() => { if (!cache) load(); }, [load]);
  const changeTab = (t: string) => { setSelected(null); setTab(t); };

  const g = data?.groups;
  const live = g ? g.open.filter(biddingNow) : [];
  const done = g ? g.open.filter((i) => !biddingNow(i)) : [];
  const tabs = [
    { id: 'open', label: 'Open now', count: live.length }, { id: 'closed', label: 'Closed, not listed', count: done.length },
    { id: 'upcoming', label: 'Upcoming', count: g?.upcoming.length ?? 0 },
    { id: 'sme', label: 'SME', count: g?.sme?.length ?? 0 },
    { id: 'last10', label: 'Last 10 listings', count: Math.min(10, g?.listed.length ?? 0) },
    { id: 'drhp_filed', label: 'DRHP filed', count: data?.totals?.drhp_filed ?? g?.drhp_filed.length ?? 0 }, { id: 'listed', label: 'Track record', count: data?.totals?.listed ?? g?.listed.length ?? 0 }, { id: 'model', label: 'Model' },
  ];
  if (error && !data) return <EmptyState action={<Button size="sm" onClick={load}>Retry</Button>}>{error instanceof Error ? error.message : 'The IPO page could not be loaded.'}</EmptyState>;
  if (!data) return <p role="status" aria-busy="true">Loading IPOs…</p>;
  const learning = data.model.state !== 'passed';
  const detail = selected ? <IpoDetail key={selected.id} id={selected.id} onClose={() => setSelected(null)} /> : null;
  return (
    <section aria-label="IPOs" className="ipo-page">
      <header className="ipo-head">
        <p className="ui-muted">Mainboard issues on NSE. Bids are read from the exchange during bidding; listing-day prices are as traded on NSE that day.
          {data.sources.last_bid_reading ? ` Last bid reading ${formatIST(data.sources.last_bid_reading)}.` : ' No bid reading stored yet.'}</p>
        <Chip tone={data.model.state === 'passed' ? 'positive' : 'caution'} title={data.model.reason ?? undefined}>{data.model.state === 'passed' ? 'Model passed' : data.model.state === 'learning' ? 'Learning mode' : 'Model not trained'}</Chip>
      </header>
      {!data.sources.nse_enabled && <Banner tone="info">Exchange reading is switched off on the server, so the lists only change when the history build runs.</Banner>}
      {data.sources.nse_enabled && data.sources.watch_enabled === false && <Banner tone="info">The IPO watch is switched off on the server (IPO_WATCH_ENABLED), so open issues are only read when the refresh script runs.</Banner>}
      {learning && <p className="ipo-note">Each verdict adds up layers: bids, the offer document, the issue and the market. The trained model is one more layer, and it is shown but not counted until it passes its yearly tests.</p>}
      <Tabs label="IPO lists" items={tabs} active={tab} onChange={changeTab} />
      {tab === 'open' && (() => {
        const card = (i: IpoCard) => <OpenCard key={i.id} issue={i} selected={selected?.id === i.id} onOpen={() => setSelected(selected?.id === i.id ? null : i)} />;
        return (
          <>
            <OpenTiles open={live} listed={g!.listed} onLast10={() => changeTab('last10')} />
            {live.length ? <div className="ipo-grid">{live.map(card)}</div> : <EmptyState>No mainboard issue is taking bids right now.</EmptyState>}
            {done.length > 0 && <p className="ui-muted ipo-small">{done.length} {done.length === 1 ? 'issue has' : 'issues have'} closed and {done.length === 1 ? 'is' : 'are'} waiting to list: see the Closed, not listed tab.</p>}
            {detail}
          </>
        );
      })()}
      {tab === 'closed' && (done.length ? (
        <section className="ipo-closed" aria-label="Bidding closed, waiting to list">
          <div className="ipo-sech"><h2>Bidding closed, waiting to list</h2><span className="ipo-cnt">{done.length} · final bids, verdict kept for the record · moves to Last 10 listings on its listing day</span></div>
          <div className="ipo-grid">{done.map((i) => <OpenCard key={i.id} issue={i} selected={selected?.id === i.id} onOpen={() => setSelected(selected?.id === i.id ? null : i)} />)}</div>
          {detail}
        </section>
      ) : <EmptyState>No mainboard issue has closed and is waiting to list.</EmptyState>)}
      {tab !== 'open' && tab !== 'closed' && tab !== 'sme' && tab !== 'model' && detail}
      {tab === 'sme' && <SmePanel rows={g!.sme ?? []} selected={selected} onOpen={(i) => setSelected(selected?.id === i.id ? null : i)} detail={detail} />}
      {tab === 'upcoming' && <Panel title={`Opening in the next ${data.totals?.upcoming_days ?? 10} days`} note="from NSE's upcoming list">
        <SimpleList label="Upcoming issues" rows={g!.upcoming} onOpen={setSelected} cols={['Board', 'Opens', 'Closes', 'Price band', 'Issue size', 'Layers so far']}
          empty={`No issue on NSE's upcoming list opens in the next ${data.totals?.upcoming_days ?? 10} days. A mainboard issue usually appears there about a week before bidding.`}
          cells={(i) => [i.board === 'sme' ? (i.exchange === 'bse' ? 'BSE SME' : 'NSE SME') : 'Mainboard', day(i.open_date), day(i.close_date), band(i), crore(i.size_cr), layersSoFar(i.verdict)]} />
        {(data.totals?.upcoming_later ?? 0) > 0 && <p className="ui-muted ipo-small">{data.totals!.upcoming_later} more on NSE's list open later than that.</p>}
        <p className="ui-muted ipo-small">Before bidding, the document, the issue and the market layers are already judged. The verdict comes once bids arrive.</p></Panel>}
      {tab === 'last10' && <LastListings rows={g!.listed} onOpen={setSelected} />}
      {tab === 'drhp_filed' && <Panel title="Draft offer documents filed with SEBI" note={`${data.totals?.drhp_filed ?? g!.drhp_filed.length} awaiting dates${data.totals?.drafts_unread ? ` · ${data.totals.drafts_unread} not read yet` : ''}`}>
        <SimpleList label="DRHP filed" rows={g!.drhp_filed} empty="No draft offer document is stored yet." onOpen={setSelected} cols={['Issue size']} cells={(i) => [crore(i.size_cr)]} />
        <p className="ui-muted ipo-small">A DRHP is a draft. Numbers and the issue size can change in the RHP, so these get no verdict, only the key points. The newest filings are read first, a few every 3 hours.</p></Panel>}
      {tab === 'listed' && <TrackRecord rows={g!.listed} onOpen={setSelected} />}
      {tab === 'model' && <ModelPanel model={data.model} />}
      <p className="ui-muted ipo-disclaimer">{data.disclaimer} A number that is not stored shows as {dash}.</p>
    </section>
  );
}

/** SME issues on NSE's Emerge platform and BSE's SME platform: bids by category (NSE) or by price (BSE, which gives no category-wise split) and the offer
 * document's points, with no Apply or Skip (the thresholds and the model are built on mainboard listings). Issues taking bids or closed in the last week
 * show as cards; those opening soon as a list. */
function SmePanel({ rows, selected, onOpen, detail }: { rows: IpoCard[]; selected: IpoCard | null; onOpen: (i: IpoCard) => void; detail: ReactNode }) {
  const live = rows.filter((i) => i.status !== 'upcoming');
  const soon = rows.filter((i) => i.status === 'upcoming');
  return (
    <section className="ipo-closed" aria-label="SME issues">
      <div className="ipo-sech"><h2>SME issues on NSE Emerge and BSE SME</h2><span className="ipo-cnt">{live.length} taking bids or waiting to list · {soon.length} opening soon</span></div>
      <p className="ui-muted ipo-small">Bids and the offer document's red, amber and good points are read as for mainboard issues. There is no Apply or Skip: the thresholds and the model are built on mainboard listings, and SME issues are small, one lot is a large sum and a market maker sits on the book. BSE's own pages give no category-wise (QIB/NII/retail) split, only a price-wise demand curve.</p>
      {live.length ? <div className="ipo-grid">{live.map((i) => <OpenCard key={i.id} issue={i} selected={selected?.id === i.id} onOpen={() => onOpen(i)} />)}</div>
        : <EmptyState>No SME issue is taking bids or waiting to list.</EmptyState>}
      {detail}
      {soon.length > 0 && <SimpleList label="SME issues opening soon" rows={soon} onOpen={onOpen} cols={['Opens', 'Closes', 'Price band', 'Issue size']}
        empty="" cells={(i) => [day(i.open_date), day(i.close_date), band(i), crore(i.size_cr)]} />}
    </section>
  );
}

const rs = (n: number | null | undefined) => (n == null ? dash : `${n < 0 ? '−' : ''}₹${Math.abs(n).toLocaleString('en-IN', { maximumFractionDigits: 2 })}`);

/** The ML GMP forward test: the model's expected listing-day gain times the issue price, written once an issue's final bids are in and before it lists, then
 * scored on the listing. Shown here only, as a record, until enough listings are scored to judge it. */
export function ForwardPanel({ f }: { f: ForwardTest }) {
  const trusted = f.scored >= f.min_to_trust;
  return (
    <Panel title="ML GMP forward test" note={`${f.made} calls made · ${f.scored} scored on listing`}>
      <div className="ipo-tiles">
        <Tile value={f.direction_right_pct == null ? dash : `${Math.round(f.direction_right_pct)}%`} label="Direction right" sub="listed higher or not, as called" />
        <Tile value={f.avg_miss_pct == null ? dash : `${f.avg_miss_pct.toFixed(1)} pts`} label="Average miss" sub="expected vs actual listing-day gain" />
        <Tile value={rs(f.avg_miss_rs)} label="Average miss a share" tone={trusted ? '' : 'ipo-amber'} sub={trusted ? undefined : `${f.min_to_trust - f.scored} more listings before it is judged`} />
      </div>
      <p className="ui-muted ipo-small">The ML GMP is the model's expected listing-day gain times the issue price. It is written when an issue's final bids are in, before it lists, and checked against the listing-day close on NSE. It is not a grey market figure and not advice, and it is not shown beside an issue until {f.min_to_trust} listings are scored.</p>
      {f.recent.length > 0 ? (
        <div className="ipo-scroll">
          <table className="ipo-table" aria-label="ML GMP calls"><thead><tr><th>Issue</th><th>Issue price</th><th>ML GMP</th><th>Expected gain</th><th>Actual a share</th><th>Actual gain</th></tr></thead>
            <tbody>{f.recent.map((r) => (
              <tr key={`${r.symbol}-${r.made_at}`}><td>{r.symbol ?? r.company_name}</td><td>{rs(r.issue_price)}</td><td className={gainTone(r.gmp_rs)}>{rs(r.gmp_rs)}</td>
                <td className={gainTone(r.expected_gain_pct)}>{pct(r.expected_gain_pct, true)}</td><td className={gainTone(r.actual_rs)}>{r.actual_rs == null ? 'not listed yet' : rs(r.actual_rs)}</td>
                <td className={gainTone(r.actual_gain_close_pct)}>{pct(r.actual_gain_close_pct, true)}</td></tr>))}</tbody></table>
        </div>
      ) : <p className="ui-muted">No call yet. The first is written on the evening an issue closes with its final bids.</p>}
    </Panel>
  );
}

const VERDICT_WORD = { apply: 'Apply', apply_small: 'Apply small', skip: 'Skip' } as const;

export function VerdictCell({ r }: { r: VerdictRecord | undefined }) {
  if (!r) return <span className="ui-muted">{dash}</span>;
  const how = r.source === 'rebuilt' ? 'Worked out afterwards from the closing bids, the document and the market of its dates, without the model' : 'Kept the evening bidding closed, before listing';
  return (<span title={how}>{VERDICT_WORD[r.verdict]}{r.source === 'rebuilt' ? '*' : ''}{' '}
    {r.right == null ? <span className="ui-muted">(not scored yet)</span> : r.right ? <b className="ipo-up">right</b> : <b className="ipo-down">wrong</b>}</span>);
}

export function VerdictTrackPanel({ t }: { t: VerdictTrack }) {
  const rows: [string, TrackBlock][] = [['Kept before listing', t.live], ['Worked out afterwards', t.rebuilt]];
  return (
    <Panel title="Our verdict's track record" note={`${t.all.scored} listings scored${t.waiting ? ` · ${t.waiting} waiting for their listing` : ''}`}>
      <div className="ipo-tiles">
        <Tile value={t.all.right_pct == null ? dash : `${Math.round(t.all.right_pct)}%`} label="Verdict right" sub="Apply when it closed above the issue price, Skip when it did not" />
        <Tile value={t.live.right_pct == null ? dash : `${Math.round(t.live.right_pct)}%`} label="Kept before listing" sub={`${t.live.scored} scored`} />
      </div>
      <div className="ipo-scroll">
        <table className="ipo-table" aria-label="Verdict track record"><thead><tr><th>Records</th><th>Verdict</th><th>Issues</th><th>Right</th><th>Average listing-day close</th></tr></thead>
          <tbody>{rows.flatMap(([label, b]) => (['apply', 'apply_small', 'skip'] as const).map((v) => {
            const x = b.by_verdict[v];
            return (<tr key={`${label}-${v}`}><td>{label}</td><td>{VERDICT_WORD[v]}</td><td>{x.n}</td><td>{x.n ? `${x.right} of ${x.n}` : dash}</td>
              <td className={gainTone(x.avg_gain_pct)}>{pct(x.avg_gain_pct, true)}</td></tr>);
          }))}</tbody></table>
      </div>
      <p className="ui-muted ipo-small">Each verdict is kept the evening bidding closes and scored once the listing day is checked on NSE. Listings from before records were kept get one worked out afterwards, without the model. The points of the other layers are one input of the model, so each retraining learns how far they held up.</p>
    </Panel>
  );
}

function Panel({ title: t, note, children }: { title: string; note?: string; children: ReactNode }) {
  return <section className="ipo-sec" aria-label={t}><div className="ipo-sech"><h2>{t}</h2>{note && <span className="ipo-cnt">{note}</span>}</div>{children}</section>;
}

function Tile({ value, label, sub, tone = '' }: { value: string; label: string; sub?: string; tone?: string }) {
  return <div className="ipo-tile"><b className={tone}>{value}</b><span>{label}</span>{sub && <small>{sub}</small>}</div>;
}

function OpenTiles({ open, listed, onLast10 }: { open: IpoCard[]; listed: IpoCard[]; onLast10: () => void }) {
  const count = (t: Tone) => open.filter((i) => toneOfVerdict(i.verdict) === t).length;
  const last = [...listed].filter((r) => r.listing_date).sort((a, b) => (b.listing_date! > a.listing_date! ? 1 : -1)).slice(0, 10);
  const since = yearAgoIST();
  const recent = last.filter((r) => r.outcome?.gain_close_pct != null && r.listing_date! >= since);
  const avg = recent.length ? recent.reduce((a, r) => a + (r.outcome!.gain_close_pct as number), 0) / recent.length : null;
  const stale = last.some((r) => r.listing_date! < since);
  const next = open.map((i) => i.close_date).filter((d): d is string => !!d && d >= todayIST()).sort()[0] ?? null;
  return (
    <div className="ipo-tiles">
      <Tile value={String(count('apply'))} label="Apply" sub="bids, document and market agree" tone="ipo-up" />
      <Tile value={String(count('small'))} label="Apply small" sub="one lot, spare cash only" tone="ipo-amber" />
      <Tile value={String(count('skip'))} label="Skip" sub="weak demand or red flags" tone="ipo-down" />
      <Tile value={String(count('none'))} label="No verdict yet" sub="waits for bids" />
      <button type="button" className="ipo-tile ipo-tile-link" onClick={onLast10} aria-label="Last 10 listings: see each one">
        <b className={gainTone(avg)}>{pct(avg, true)}</b><span>Last 10 listings</span><small>{recent.length ? `average close of the ${recent.length} checked${stale ? ' from the past year' : ''} · see each one` : stale ? 'none from the past year is checked · see each one' : 'see each one'}</small>
      </button>
      <Tile value={next ? day(next) : dash} label="Next bidding close" sub={next === todayIST() ? 'today' : 'last day of bidding'} />
    </div>
  );
}

function flagText(i: IpoCard): string {
  if (!i.flag_counts) return 'Not read yet';
  const { red, amber, good } = i.flag_counts;
  return `${red} red · ${amber} amber · ${good} good`;
}

const KIND_NAME: Record<string, string> = { rhp: 'red herring prospectus', prospectus: 'prospectus', drhp: 'draft (DRHP)' };

export function docStateText(d: DocState | null | undefined): string {
  if (!d) return 'Document not read yet';
  const name = KIND_NAME[d.kind ?? ''] ?? 'offer document';
  switch (d.state) {
    case 'none': return 'No offer document on NSE yet';
    case 'queued': return d.place ? `${name[0].toUpperCase()}${name.slice(1)} queued: ${d.place === 1 ? 'next to read' : `number ${d.place} to read`}` : `${name[0].toUpperCase()}${name.slice(1)} waiting to be read`;
    case 'reading': return `Reading the ${name} now`;
    case 'read_no_flags': return `${name[0].toUpperCase()}${name.slice(1)} read, no findings stored`;
    default: return `Could not read the ${name}${d.reason ? ` (${d.reason})` : ''}${d.retry_after ? `. Trying again after ${formatIST(d.retry_after)}` : ''}`;
  }
}

function FlagChips({ counts, doc }: { counts: IpoCard['flag_counts']; doc?: DocState | null }) {
  if (!counts) return <span className={`ipo-pill ${doc && (doc.state === 'failed' || doc.state === 'unavailable') ? 'ipo-pill-amber' : ''}`}>{docStateText(doc)}</span>;
  return (<>
    <span className={`ipo-pill ${counts.red ? 'ipo-pill-red' : ''}`}>{counts.red} red {counts.red === 1 ? 'flag' : 'flags'}</span>
    <span className={`ipo-pill ${counts.amber ? 'ipo-pill-amber' : ''}`}>{counts.amber} amber</span>
    <span className={`ipo-pill ${counts.good ? 'ipo-pill-green' : ''}`}>{counts.good} good</span>
  </>);
}

function layersSoFar(v: Verdict | null): string {
  const judged = (v?.layers ?? []).filter((l) => l.points !== null && l.counted);
  if (!judged.length) return dash;
  return judged.map((l) => `${l.label.split(' (')[0]} ${signed(l.points as number)}`).join(' · ');
}

/** The points each layer can give when the API is older than its own min and max. Same as verdict.RANGES on the server. */
const LAYER_RANGE: Record<string, [number, number]> = { demand: [-2, 2], document: [-2, 1], issue: [-1, 0], market: [-1, 1], model: [-1, 1] };
const SCALE = 2;   // every layer is drawn on the same -2..+2 line, so a layer that can move the total more takes more room
const at = (v: number) => ((v + SCALE) / (2 * SCALE)) * 100;
const SHORT: Record<string, string> = { demand: 'Demand (bids)', document: 'Offer document', issue: 'The issue', market: 'Market mood', model: 'Trained model' };

export function allotmentText(c: number | null | undefined): string {
  if (c == null) return dash;
  if (c >= 0.95) return 'almost certain';
  if (c <= 0) return dash;
  return `about 1 in ${Math.max(1, Math.round(1 / c))}`;
}

/** How the verdict is weighted: each layer on the same -2..+2 line, the shaded part the points it can give, the solid part what it gives now;
 * then the total on the scale the layers can reach, with the points where the verdict turns into Apply small and Apply. */
export function WeightChart({ v, full = false }: { v: Verdict | null; full?: boolean }) {
  const layers = v?.layers ?? [];
  if (!layers.length) return null;
  const [lo, hi] = v?.score_range ?? [-7, 5];
  const th = v?.thresholds ?? { apply_small: 1, apply: 3 };
  const score = v?.score ?? null;
  const pos = (x: number) => ((Math.min(hi, Math.max(lo, x)) - lo) / (hi - lo)) * 100;
  const demand = layers.find((l) => l.key === 'demand');
  const capped = demand && demand.points !== null && demand.min !== undefined && demand.full_min !== undefined && (demand.min !== demand.full_min || demand.max !== demand.full_max);
  return (
    <section className={`ipo-weights${full ? ' ipo-weights-full' : ''}`} aria-label="How the verdict is weighted">
      <div className="ipo-weights-head"><strong>How it is weighted</strong><span className="ui-muted ipo-small">shaded: what each layer can give · solid: what it gives now</span></div>
      <ul className="ipo-wrows">
        {layers.map((l) => {
          const [fmin, fmax] = [l.full_min ?? LAYER_RANGE[l.key]?.[0] ?? -1, l.full_max ?? LAYER_RANGE[l.key]?.[1] ?? 1];
          const [mn, mx] = [l.min ?? fmin, l.max ?? fmax];
          const p = l.counted ? l.points : l.reading ?? null;
          const off = l.points === null || !l.counted;
          const value = l.points === null ? dash : !l.counted ? 'not counted' : signed(l.points);
          const words = `${SHORT[l.key] ?? l.label}: ${l.points === null ? 'not judged yet' : !l.counted ? `would give ${p === null ? dash : signed(p)}, not counted` : `${signed(l.points)}`} (can give ${signed(fmin)} to ${signed(fmax)}${mn !== fmin || mx !== fmax ? `, ${signed(mn)} to ${signed(mx)} for now` : ''})`;
          return (
            <li key={l.key} className={`ipo-wrow ipo-tip${off ? ' ipo-wrow-off' : ''}`} aria-label={words} data-tip={words}>
              <span className="ipo-wlabel">{SHORT[l.key] ?? l.label}</span>
              <span className="ipo-wtrack" aria-hidden="true">
                <i className="ipo-wfull" style={{ left: `${at(fmin)}%`, width: `${at(fmax) - at(fmin)}%` }} />
                {(mn !== fmin || mx !== fmax) && <i className="ipo-wnow" style={{ left: `${at(mn)}%`, width: `${Math.max(1.5, at(mx) - at(mn))}%` }} />}
                {p !== null && p !== 0 && <i className={`ipo-wpts ${off ? 'ipo-wpts-off' : p > 0 ? 'ipo-wpts-up' : 'ipo-wpts-down'}`} style={{ left: `${at(Math.min(0, p))}%`, width: `${at(Math.abs(p)) - at(0)}%` }} />}
                <i className="ipo-wzero" />
              </span>
              <b className={off ? 'ui-muted' : gainTone(l.points)}>{value}</b>
              <small className="ipo-wrange">{signed(fmin)} to {signed(fmax)}</small>
              {full && <span className="ipo-wtext">{l.text}</span>}
            </li>
          );
        })}
      </ul>
      <div className="ipo-wtotal ipo-tip" data-tip={`Total ${score === null ? 'not known' : signed(score)} (Skip below ${signed(th.apply_small)}, Apply small from ${signed(th.apply_small)}, Apply from ${signed(th.apply)})`} aria-label={`Total ${score === null ? 'not known' : signed(score)} on a scale of ${signed(lo)} to ${signed(hi)}. Apply small from ${signed(th.apply_small)}, Apply from ${signed(th.apply)} with no red flag.`}>
        <span className="ipo-wlabel"><strong>Total</strong></span>
        <span className="ipo-wscale" aria-hidden="true">
          <i className="ipo-wz ipo-wz-skip" style={{ left: 0, width: `${pos(th.apply_small - 0.5)}%` }} />
          <i className="ipo-wz ipo-wz-small" style={{ left: `${pos(th.apply_small - 0.5)}%`, width: `${pos(th.apply - 0.5) - pos(th.apply_small - 0.5)}%` }} />
          <i className="ipo-wz ipo-wz-apply" style={{ left: `${pos(th.apply - 0.5)}%`, width: `${100 - pos(th.apply - 0.5)}%` }} />
          {score !== null && <i className="ipo-wmark" style={{ left: `${pos(score)}%` }} />}
        </span>
        <b>{score === null ? dash : signed(score)}</b>
        <small className="ipo-wrange">{signed(lo)} to {signed(hi)}</small>
      </div>
      <p className="ipo-wlegend ui-muted ipo-small"><span className="ipo-down">Skip</span> below {signed(th.apply_small)} · <span className="ipo-amber">Apply small</span> from {signed(th.apply_small)} · <span className="ipo-up">Apply</span> from {signed(th.apply)} with no red flag in the document</p>
      {capped && <p className="ipo-small ipo-wnote">{v?.bid_phase?.label ?? 'Early reading'}: bids can give {signed(demand!.min!)} to {signed(demand!.max!)} now. From 3 PM on the last bidding day they count in full, {signed(demand!.full_min!)} to {signed(demand!.full_max!)}.</p>}
    </section>
  );
}

const AIM_HEAD: Record<string, string> = { hold: 'one lot, to hold after listing', listing_gain: 'one lot, for the listing gain' };

/** The verdict. On a card: the chips and three key numbers, as in the mock. In the full analysis: the verdict for a retail application, why, and every layer's
 * weight with the reason it gives. */
export function VerdictBlock({ v, big = false }: { v: Verdict | null; big?: boolean }) {
  if (!v) return null;
  const layers = v.layers ?? [];
  if (v.held_reason) return (
    <div className="ipo-verdict ipo-verdict-none" role="status"><strong>No verdict</strong><span>{v.held_reason}</span>
      {big && layers.length > 0 && <WeightChart v={v} full />}</div>);
  const d = v.decision;
  const meta = d?.verdict ? VERDICT[d.verdict] : null;
  const tone = toneOfVerdict(v);
  const ml = layers.find((l) => l.key === 'model');
  const chips = (
    <div className="ipo-chips">
      {meta ? <Chip tone={meta.tone}>{meta.label}</Chip> : <Chip tone="neutral">No verdict</Chip>}
      {d?.aim && <Chip tone={d.aim.key === 'hold' ? 'positive' : 'info'} title={d.aim.text}>{d.aim.key === 'hold' ? 'to hold' : 'for listing gain'}</Chip>}
      {v.early && <Chip tone="info" title="Readings before 3 PM IST on the last day never count against an issue">{v.bid_phase ? `${v.bid_phase.label} · early` : 'Early reading'}</Chip>}
    </div>
  );
  const model = <li><small>Model: chance it lists higher</small><b>{v.p_higher === null ? dash : `${Math.round(v.p_higher * 100)}%`}{ml && !ml.counted && v.p_higher !== null ? <small> not counted</small> : null}</b></li>;
  const allot = <li><small>Retail allotment</small><b>{allotmentText(d?.allotment_chance)}</b></li>;
  if (!big) return (
    <div className="ipo-verdict-lite">
      {chips}
      <ul className="ipo-keys ipo-keys-lined">
        <li><small>Layers add up to</small><b>{v.score == null ? dash : `${signed(v.score)} pts`}</b></li>
        {model}{allot}
      </ul>
    </div>
  );
  return (
    <div className={`ipo-verdict ipo-verdict-${tone}`}>
      <div className="ipo-verdict-top">
        <div className="ipo-verdict-title"><span className="ui-muted ipo-small">Verdict for a retail application</span>
          <h3 className={tone === 'apply' ? 'ipo-up' : tone === 'small' ? 'ipo-amber' : tone === 'skip' ? 'ipo-down' : ''}>
            {meta ? `${meta.label}${d?.aim && d.verdict !== 'skip' ? `: ${AIM_HEAD[d.aim.key]}` : ''}` : 'No verdict yet'}</h3></div>
        <Ring v={v} tone={tone} size="lg" />
      </div>
      {chips}
      <ul className="ipo-keys ipo-keys-lined">
        <li><small>Money blocked per lot</small><b>{rupees(v.lot_value)}</b></li>
        {model}{allot}
        <li><small>Expected value per lot</small><b className={gainTone(num(d?.expected_value))}>{rupees(d?.expected_value)}</b></li>
      </ul>
      {v.early && <ProjectionLine p={v.projection ?? null} />}
      {d && (d.reasons.length > 0 || d.aim) && <ul className="ipo-reasons">{d.reasons.map((r) => <li key={r}>{r}</li>)}{d.aim && <li>{d.aim.text}</li>}</ul>}
      {layers.length > 0 && <WeightChart v={v} full />}
      {v.rule && <p className={`ipo-small ${v.rule.passes ? 'ipo-up' : 'ui-muted'}`}>{v.rule.text}</p>}
      {v.model_state !== 'passed' && <span className="ipo-pill ipo-pill-amber ipo-fit">Learning mode: the model is shown, not counted, until it passes its yearly tests</span>}
    </div>
  );
}

/** Where an early reading is likely to close, from past issues that stood the same way with the same number of bidding days left. */
export function ProjectionLine({ p }: { p: Projection }) {
  if (!p) return null;
  if (!p.available || !p.final) return <p className="ui-muted ipo-small" aria-label="Projected close">Projected close: not yet. {p.reason}</p>;
  const f = p.final;
  const part = (k: string, label: string) => (f[k] ? `${label} near ${times(f[k].median)} (${times(f[k].low)} to ${times(f[k].high)})` : null);
  const bits = [part('qib', 'QIB'), part('nii', 'NII'), part('retail', 'retail'), part('total', 'total')].filter(Boolean);
  return <p className="ipo-small ipo-projection" aria-label="Projected close">Projected close, from the {p.neighbours} nearest past issues with {p.days_left === 0 ? 'the last day to go' : `${p.days_left} bidding day${p.days_left === 1 ? '' : 's'} left`}: {bits.join(', ')}.</p>;
}

const QBAND: Record<string, 'positive' | 'caution' | 'negative'> = { strong: 'positive', fair: 'caution', weak: 'negative' };

/** The business quality score from the offer document: one line on a card, every part in the full analysis. */
export function QualityBlock({ q, full = false }: { q: Quality | undefined; full?: boolean }) {
  if (!q) return full ? <p className="ui-muted ipo-small">Business quality is scored once the offer document is read.</p> : null;
  const head = q.score === null
    ? <span className="ui-muted">Business quality: not scored{full && q.reason ? `. ${q.reason}` : ''}</span>
    : <span>Business quality <b>{q.score}/100</b> {q.band && <Chip tone={QBAND[q.band]}>{q.band}</Chip>}</span>;
  if (!full) return <p className="ipo-small ipo-quality-line">{head}</p>;
  return (
    <div className="ipo-quality">
      <p className="ipo-quality-head">{head}</p>
      <ul className="ipo-layers ipo-flow" aria-label="How the business quality score is built">
        {q.parts.map((p) => (
          <li key={p.key} className={p.points === null ? 'ipo-layer-unknown' : p.points >= p.max * 0.7 ? 'ipo-layer-plus' : p.points < p.max * 0.35 ? 'ipo-layer-minus' : ''}>
            <b>{p.points === null ? dash : `${p.points}/${p.max}`}</b><span><strong>{p.label}</strong> {p.text}{p.page ? ` (page ${p.page})` : ''}</span>
          </li>
        ))}
      </ul>
      <p className="ui-muted ipo-small">Scored from the {q.document_kind ? q.document_kind.toUpperCase() : 'offer document'} over the parts that could be read ({q.known_points} of 100 points). A part with a dash was not read and is left out.</p>
    </div>
  );
}

export function CategoryBars({ sub, compact = false }: { sub: Subscription; compact?: boolean }) {
  if (!sub) return <p className="ui-muted ipo-small">No category bids stored yet.</p>;
  const rows = CAT_ROWS.filter(([k]) => sub.categories[k] !== undefined && (!compact || !['bnii', 'snii'].includes(k)));
  const max = Math.max(1, ...rows.map(([k]) => sub.categories[k]?.times ?? 0));
  return (
    <div className="ipo-bars" role="table" aria-label="Times subscribed by category">
      {rows.map(([k, label]) => {
        const t = sub.categories[k]?.times;
        return (
          <div role="row" key={k} className={`ipo-bar ipo-tip${k === 'total' ? ' ipo-bar-total' : ''}${label.startsWith('  ') ? ' ipo-bar-sub' : ''}`}
            data-tip={t == null ? `${label.trim()}: no reading` : `${label.trim()}: bids for ${times(t)} the shares on offer`}>
            <span role="cell" className="ipo-bar-label">{label.trim()}</span>
            <span role="cell" className="ipo-bar-track">{t != null && <i className={barTone(t)} style={{ width: `${Math.max(2, (Math.log1p(t) / Math.log1p(max)) * 100)}%` }} />}</span>
            <span role="cell" className="ipo-bar-value">{times(t)}</span>
          </div>
        );
      })}
      <p className="ui-muted ipo-bars-note">{sub.is_final ? 'Final bids' : 'Latest reading'} · {formatIST(sub.taken_at)} · source {sub.source === 'allotment_notice' ? 'basis of allotment notice' : 'NSE'}</p>
    </div>
  );
}

const DOC_NAME: Record<string, string> = { rhp: 'red herring prospectus', prospectus: 'prospectus', drhp: 'draft offer document' };
const SUM_ROWS: [string, string][] = [['revenue', 'Revenue'], ['pat', 'Profit after tax'], ['ebitda', 'EBITDA'], ['net_worth', 'Net worth'], ['borrowings', 'Borrowings'], ['cfo', 'Cash from operations']];

/** What the offer document says, in brief: what the company does, the latest full year's figures with the page each was read on, growth, margin,
 * the issue's P/E against its listed peers, the use of the money and the risks the document puts first. Every figure was checked on its page. */
export function DocumentSummary({ s, full = false }: { s: DocSummary | null | undefined; full?: boolean }) {
  if (!s) return null;
  const docName = DOC_NAME[s.kind] ?? 'offer document';
  const fig = (k: string) => s.figures[k];
  const rows = SUM_ROWS.filter(([k]) => fig(k));
  const money = (f: Figure) => { const v = num(f.value); return v == null ? dash : `₹${v.toLocaleString('en-IN', { maximumFractionDigits: 0 })} cr`; };
  const peers = s.peers.filter((p) => p.pe);
  const ipe = s.issue_pe_post ?? s.issue_pe;
  const after = s.issue_pe_post != null ? ' on the shares after the issue' : '';
  const pe = ipe != null && s.peer_pe_median != null
    ? `Issue P/E ${ipe.toFixed(1)}${after} against a median of ${s.peer_pe_median.toFixed(1)} for ${s.peers_with_pe} listed peer${s.peers_with_pe === 1 ? '' : 's'} named in the document${s.peer_pe_from === 'stored' ? ' (their trailing P/E stored in the app)' : s.peer_pe_from === 'document' ? ' (their P/E as the document prints it)' : ''}${ipe > s.peer_pe_median * 1.2 ? ': priced above its peers' : ipe < s.peer_pe_median * 0.8 ? ': priced below its peers' : ': priced in line with its peers'}.`
    : ipe != null ? `Issue P/E ${ipe.toFixed(1)}${after}; no P/E for the listed peers is stored or printed in the document, so it is not compared.` : null;
  const peBasis = s.issue_pe != null && s.issue_eps ? ` Worked out as the upper price band over diluted EPS of ₹${s.issue_eps}${s.issue_eps_page ? ` (p.${s.issue_eps_page})` : ''}${s.issue_pe_post != null ? `, which is ${s.issue_pe.toFixed(1)}x on the shares before the issue; the fresh issue adds about ${s.post_issue_dilution_pct ?? '—'}% more shares` : ''}.` : '';
  const said = (label: string, x: Said) => x ? <li><strong>{label}</strong> <span>{x.text}</span>{x.page ? <span className="ipo-pg">p. {x.page}</span> : null}</li> : null;
  return (
    <section className="ipo-docsum" aria-label="From the offer document">
      <div className="ipo-docsum-head"><strong>From the {docName}</strong>
        <span className="ui-muted ipo-small">{s.pages ? `${s.pages} pages read` : 'read'} on {formatIST(s.built_at)}{s.figures_checked ? ` · ${s.figures_checked} figures checked on their page` : ''}</span></div>
      {s.rereading && <p className="ipo-small ipo-docsum-note" role="status">Being read again with the newer reader; these are the earlier reading's figures until it finishes.</p>}
      <ul className={`ipo-docsum-said${full ? ' ipo-flow' : ''}`}>{said('What it does', s.business)}{full && said('Use of the money', s.objects)}{said('Risks put first', s.top_risks)}{full && said('Promoter holding', s.promoter_holding)}</ul>
      {rows.length > 0 ? (
        <dl className="ipo-docsum-figs" aria-label={`${s.latest_year ?? 'Latest year'} figures`}>
          {rows.map(([k, label]) => { const f = fig(k);
            const byTitle = f.by === 'both' ? 'Read by code and confirmed by Gemini’s own copy of the table' : f.by === 'gemini' ? 'Copied from the table by Gemini, then found on this page by code' : 'Read from the table by code';
            return <div key={k}><dt>{label} {s.latest_year}</dt><dd>{money(f)}</dd>
              <dd className={`ipo-pg${f.disagreement ? ' ipo-disagree' : ''}`} title={f.disagreement ? `Code read this; Gemini's own copy of the table read ${f.disagreement} here instead` : byTitle}>
                p. {f.page ?? dash} {f.disagreement ? '⚠' : '✓'}</dd></div>; })}
          {s.revenue_cagr_pct != null && <div><dt>Revenue growth a year{s.revenue_cagr_years ? ` (${s.revenue_cagr_years} yrs)` : ''}</dt><dd className={gainTone(s.revenue_cagr_pct)}>{pct(s.revenue_cagr_pct, true)}</dd></div>}
          {s.pat_margin_pct != null && <div><dt>Profit margin</dt><dd className={gainTone(s.pat_margin_pct)}>{pct(s.pat_margin_pct)}</dd></div>}
          {s.roe_pct != null && <div><dt>Return on net worth</dt><dd>{pct(s.roe_pct)}</dd></div>}
          {s.debt_to_net_worth != null && <div><dt>Debt to net worth</dt><dd>{s.debt_to_net_worth.toFixed(2)}</dd></div>}
        </dl>
      ) : <p className="ui-muted ipo-small">The results table was not read from this document yet.</p>}
      {pe && <p className="ipo-small">{pe}{peBasis}</p>}
      {full && peers.length > 0 && (
        <div className="ipo-scroll"><table className="ipo-table" aria-label="Listed peers in the offer document">
          <thead><tr><th>Peer named in the document</th><th>P/E</th><th>Diluted EPS (₹)</th><th>RoNW %</th><th>Page</th></tr></thead>
          <tbody>{peers.map((p) => <tr key={p.name}><td className="ipo-name">{p.name}</td><td>{p.pe ?? dash}</td><td>{p.eps_diluted ?? dash}</td><td>{p.ronw ?? dash}</td><td>{p.page ?? dash}</td></tr>)}</tbody>
        </table></div>
      )}
    </section>
  );
}

const CARD_CATS: [string, string][] = [['qib', 'QIB'], ['bnii', 'bNII'], ['snii', 'sNII'], ['nii', 'NII'], ['retail', 'Retail'], ['employee', 'Employee']];

/** Category bars on a card, as in the mock: QIB, big and small NII (or NII when the split is not stored), retail and employees, on a log scale. */
function CardBars({ sub }: { sub: Subscription }) {
  if (!sub) return <p className="ui-muted ipo-small">No category bids stored yet.</p>;
  const c = sub.categories;
  const rows = CARD_CATS.filter(([k]) => c[k]?.times != null && !(k === 'nii' && (c.bnii?.times != null || c.snii?.times != null)));
  const max = Math.max(1, ...rows.map(([k]) => c[k]?.times ?? 0));
  return (
    <div className="ipo-bars" role="table" aria-label="Times subscribed by category">
      {rows.map(([k, label]) => { const t = c[k]?.times as number;
        return <div role="row" key={k} className="ipo-bar ipo-tip" data-tip={`${label}: bids for ${times(t)} the shares on offer`}><span role="cell" className="ipo-bar-label">{label}</span>
          <span role="cell" className="ipo-bar-track"><i className={barTone(t)} style={{ width: `${Math.max(2, (Math.log1p(t) / Math.log1p(max)) * 100)}%` }} /></span>
          <span role="cell" className="ipo-bar-value">{times(t)}</span></div>; })}
    </div>
  );
}

export function valuationText(s: DocSummary | null | undefined): string | null {
  const ipe = s?.issue_pe_post ?? s?.issue_pe;
  if (!s || ipe == null) return null;
  return s.peer_pe_median != null ? `P/E ${ipe.toFixed(0)}x vs peers ${s.peer_pe_median.toFixed(0)}x` : `P/E ${ipe.toFixed(0)}x`;
}

function OpenCard({ issue: i, selected, onOpen }: { issue: IpoCard; selected: boolean; onOpen: () => void }) {
  const tone = toneOfVerdict(i.verdict);
  const closed = !biddingNow(i);
  const sub = i.subscription;
  const total = sub?.categories.total?.times;
  const when = sub ? `${i.verdict?.bid_phase && !sub.is_final ? `${i.verdict.bid_phase.label}, ` : sub.is_final ? 'final, ' : ''}${formatIST(sub.taken_at)}` : null;
  const val = valuationText(i.doc_summary);
  const ipe = i.doc_summary?.issue_pe_post ?? i.doc_summary?.issue_pe;
  const peHigh = ipe != null && i.doc_summary?.peer_pe_median != null && ipe > i.doc_summary.peer_pe_median * 1.2;
  return (
    <article className={`ipo-card ipo-card-${tone}${selected ? ' ipo-card-on' : ''}`} aria-label={`${title(i)} IPO`}>
      <header>
        <div><h3>{title(i)}</h3><span className="ui-muted ipo-small">{i.sector?.sector ?? i.company_name} · {closed ? `bidding closed ${day(i.close_date)}` : `closes ${i.close_date === todayIST() ? 'today, 5 PM' : day(i.close_date)}`}</span></div>
        <Ring v={i.verdict} tone={tone} />
      </header>
      <div className="ipo-chips">
        {i.board === 'sme' && <span className="ipo-pill ipo-pill-amber">{i.exchange === 'bse' ? 'BSE SME' : 'NSE SME'}</span>}
        <span className="ipo-pill">{band(i)}</span>
        <span className="ipo-pill">Lot {i.lot_size ?? dash}</span>
        <span className="ipo-pill">{crore(i.size_cr)}</span>
      </div>
      <VerdictBlock v={i.verdict} />
      <WeightChart v={i.verdict} />
      {i.verdict?.early && <ProjectionLine p={i.verdict.projection ?? null} />}
      <CardBars sub={sub} />
      {sub && <p className="ui-muted ipo-small">Total {times(total)} · {when}{i.anchor_cr ? ` · anchor book ${crore(i.anchor_cr)}` : ''}</p>}
      <div className="ipo-chips"><FlagChips counts={i.flag_counts} doc={i.document} />{val && <span className={`ipo-pill${peHigh ? ' ipo-pill-amber' : ''}`}>{val}</span>}</div>
      {i.top_flags.length > 0 && <ul className="ipo-flags">{i.top_flags.map((f) => <FlagRow key={f.code} f={f} />)}</ul>}
      {i.flag_counts && i.top_flags.length === 0 && <p className="ui-muted ipo-small">The document reader found no flags.</p>}
      <QualityBlock q={i.verdict?.quality} />
      <DocumentSummary s={i.doc_summary} />
      <Button variant={selected ? 'secondary' : 'primary'} size="sm" onClick={onOpen} aria-expanded={selected}>{selected ? 'Hide full analysis' : 'Open full analysis'}</Button>
    </article>
  );
}

const kpiValue = (v: string | null, unit: string) => {
  const n = num(v);
  if (n == null) return dash;
  if (unit === '%') return `${n.toLocaleString('en-IN', { maximumFractionDigits: 2 })}%`;
  if (unit === 'cr') return `₹${n.toLocaleString('en-IN', { maximumFractionDigits: n < 100 ? 2 : 0 })} cr`;
  return n.toLocaleString('en-IN', { maximumFractionDigits: 2 });
};
const LIT_COLS: [string, string][] = [['civil', 'Civil'], ['criminal', 'Criminal'], ['regulatory', 'Regulatory'], ['disciplinary', 'Disciplinary'], ['tax', 'Tax'], ['cases', 'Cases'], ['amount_cr', '₹ cr involved']];

/** What a seasoned investor checks in the offer document, read by code with no AI: the price against the peers' multiples, book value and what recent
 * buyers and the sellers paid; the points to weigh; the company's own key figures; litigation; and the risks it puts first. Each line has its page. */
export function InvestorNotes({ n }: { n: Investor | null | undefined }) {
  if (!n) return null;
  const k0 = n.kpis[0];
  const periods = k0 ? k0.values.map((v) => v.label) : [];
  const kpis = n.kpis.filter((r) => r.values.length === periods.length && r.values.every((v, i) => v.label === periods[i]));
  const lit = n.litigation?.rows ?? [];
  const litOrder = n.litigation?.columns ?? [];
  const litCols = LIT_COLS.filter(([c]) => lit.some((r) => r[c] != null && r[c] !== ''))
    .sort(([a], [b]) => (litOrder.includes(a) ? litOrder.indexOf(a) : 99) - (litOrder.includes(b) ? litOrder.indexOf(b) : 99));
  const noSellers = !!n.fresh_only && n.sellers.length === 0;
  const info = n.points.filter((p) => p.level === 'info');
  const counted = n.points.length - info.length;
  const empty = !n.valuation.length && !n.points.length && !kpis.length && !n.sellers.length && !lit.length && !n.risks;
  return (
    <section className="ipo-notes" aria-label="Investor notes">
      <div className="ipo-sech"><h3>Investor notes</h3><span className="ipo-cnt">read by code from the document, no AI · page shown for each</span></div>
      {empty && <p className="ui-muted ipo-small">Nothing of these was found in this document yet.</p>}
      {n.valuation.length > 0 && <><h4 className="ipo-h4">Price check</h4>
        <ul className="ipo-flags ipo-flow">{n.valuation.map((v) => <li key={v.key} className="ipo-flag"><span className="ipo-dot" aria-hidden="true" /><span>{v.text}</span>{v.page ? <span className="ipo-pg">p. {v.page}</span> : <span />}</li>)}</ul></>}
      {counted > 0 && <p className="ui-muted ipo-small">{counted} red, amber and good {counted === 1 ? 'point' : 'points'} from these notes {counted === 1 ? 'is' : 'are'} counted in the flags above.</p>}
      {info.length > 0 && <><h4 className="ipo-h4">Also worth knowing</h4>
        <ul className="ipo-flags ipo-flags-boxed ipo-flow">{info.map((p, i) => <li key={`${p.key}-${i}`} className="ipo-flag"><span className={`ipo-dot ipo-dot-${p.level}`} aria-label={p.level === 'info' ? 'note' : `${p.level} point`} /><span>{p.text}{p.means ? <small className="ipo-means">What it means: {p.means}</small> : null}</span>{p.page ? <span className="ipo-pg">p. {p.page}</span> : <span />}</li>)}</ul></>}
      {(n.sellers.length > 0 || noSellers || lit.length > 0) && <div className="ipo-pair">
      {noSellers && <div><h4 className="ipo-h4">Who is selling</h4>
        <p className="ipo-small">No one. The whole issue is new shares, so all the money raised goes to the company.</p></div>}
      {n.sellers.length > 0 && <div><h4 className="ipo-h4">Who is selling and what they paid</h4>
        <div className="ipo-scroll"><table className="ipo-table" aria-label="Selling shareholders' average cost">
          <thead><tr><th>Selling shareholder</th><th>Shares held</th><th>Average cost (₹)</th><th>Page</th></tr></thead>
          <tbody>{n.sellers.map((x) => <tr key={x.name}><td className="ipo-name">{x.name}</td><td>{x.shares.toLocaleString('en-IN')}</td><td>{x.avg_cost ?? dash}</td><td>{x.page}</td></tr>)}</tbody>
        </table></div></div>}
      {lit.length > 0 && <div><h4 className="ipo-h4">Outstanding litigation</h4>
        <div className="ipo-scroll"><table className="ipo-table" aria-label="Outstanding litigation">
          <thead><tr><th>Who</th>{litCols.map(([, l]) => <th key={l}>{l}</th>)}</tr></thead>
          <tbody>{lit.map((r) => <tr key={String(r.who)}><td className="ipo-name">{String(r.who)}</td>{litCols.map(([c]) => <td key={c}>{r[c] == null ? dash : String(r[c])}</td>)}</tr>)}</tbody>
        </table></div><p className="ui-muted ipo-small">Summary table on page {n.litigation?.page}.</p></div>}
      </div>}
      {kpis.length > 0 && <><h4 className="ipo-h4">Key figures the document reports</h4>
        <div className="ipo-scroll"><table className="ipo-table" aria-label="Key performance indicators">
          <thead><tr><th>Figure</th>{periods.map((p) => <th key={p}>{p}</th>)}<th>Page</th></tr></thead>
          <tbody>{kpis.map((r) => <tr key={r.label}><td className="ipo-name">{r.label}</td>{r.values.map((v) => <td key={v.period}>{kpiValue(v.value, r.unit)}</td>)}<td>{r.page}</td></tr>)}</tbody>
        </table></div></>}
      {n.risks && n.risks.first.length > 0 && <details><summary>Risks in the order the document puts them ({n.risks.count})</summary>
        <ol className="ipo-reasons">{n.risks.first.map((r) => <li key={r.n}>{r.text} <span className="ipo-pg">p. {r.page}</span></li>)}</ol></details>}
      <p className="ui-muted ipo-small">Market value, price multiples and the sellers' gains are worked out from today's price band; every other figure is printed in the document on the page shown. Decision support, not advice.</p>
    </section>
  );
}

/** One flag; with ``means``, the line on what it means for someone deciding whether to apply goes under it. */
function FlagRow({ f, means = false }: { f: Flag; means?: boolean }) {
  return <li className="ipo-flag"><span className={`ipo-dot ipo-dot-${f.level}`} aria-label={`${f.level} flag`} />
    <span>{f.text}{means && f.means ? <small className="ipo-means">What it means: {f.means}</small> : null}</span>{f.page ? <span className="ipo-pg">p. {f.page}</span> : <span />}</li>;
}

const FLAG_GROUPS: [Flag['level'], string][] = [['red', 'Red flags'], ['amber', 'Points to watch'], ['good', 'Good points']];

/** The document's flags grouped under a heading per level, red first, each with what it means. */
export function FlagGroups({ flags }: { flags: Flag[] }) {
  const groups = FLAG_GROUPS.map(([lv, head]) => [head, flags.filter((f) => f.level === lv)] as const).filter(([, fs]) => fs.length);
  return (
    <div className="ipo-fgroups">
      {groups.map(([head, fs]) => <div key={head}><h4 className="ipo-h4">{head} ({fs.length})</h4>
        <ul className="ipo-flags ipo-flags-boxed ipo-flow">{fs.map((f) => <FlagRow key={f.code} f={f} means />)}</ul></div>)}
    </div>
  );
}

function SimpleList({ label, rows, cols, cells, empty, onOpen }: { label: string; rows: IpoCard[]; cols: string[]; cells: (i: IpoCard) => string[]; empty: string; onOpen: (i: IpoCard) => void }) {
  if (!rows.length) return <EmptyState>{empty}</EmptyState>;
  return (
    <div className="ipo-scroll">
      <table className="ipo-table" aria-label={label}><thead><tr><th>Company</th>{cols.map((c) => <th key={c}>{c}</th>)}<th>Document</th><th aria-label="Open" /></tr></thead>
        <tbody>{rows.map((i) => <tr key={i.id}><td className="ipo-name"><strong>{title(i)}</strong> <span className="ui-muted">{i.symbol ? i.company_name : ''}</span></td>
          {cells(i).map((c, n) => <td key={cols[n]}>{c}</td>)}
          <td><span className="ipo-chips"><FlagChips counts={i.flag_counts} doc={i.document} /></span></td>
          <td><Button variant="ghost" size="sm" onClick={() => onOpen(i)}>Details</Button></td></tr>)}</tbody></table>
    </div>
  );
}

const gainOn = (price: string | null | undefined, issue: string | null | undefined) => {
  const a = num(price); const b = num(issue);
  return a !== null && b ? ((a - b) / b) * 100 : null;
};

/** The ten most recent mainboard listings, each with its bids by category, the anchor book and how it traded: first-day open and close and 30 trading days on. */
function LastListings({ rows, onOpen }: { rows: IpoCard[]; onOpen: (i: IpoCard) => void }) {
  const last = [...rows].filter((r) => r.listing_date).sort((a, b) => (b.listing_date! > a.listing_date! ? 1 : -1)).slice(0, 10);
  if (!last.length) return <EmptyState>No listed issue is stored yet. The history build on the server fills this list.</EmptyState>;
  const checked = last.filter((r) => r.outcome?.gain_close_pct != null);
  const up = checked.filter((r) => (r.outcome!.gain_close_pct as number) > 0).length;
  const avg = checked.length ? checked.reduce((a, r) => a + (r.outcome!.gain_close_pct as number), 0) / checked.length : null;
  const waiting = last.length - checked.length - last.filter((r) => r.outcome?.withdrawn).length;
  const since = yearAgoIST();
  const old = last.filter((r) => r.listing_date! < since);
  const fresh = last.length - old.length;
  const judged = last.filter((r) => r.verdict_record?.right != null);
  const lastDay = last.map((r) => r.outcome?.last_close_date).filter((d): d is string => !!d).sort().pop() ?? null;
  return (
    <Panel title={`Last ${last.length} listings`} note="newest first · prices as traded on NSE">
      {old.length > 0 && <p className="ipo-note" role="status">
        {fresh ? `Only ${fresh} of these listed in the past year.` : 'None of these listed in the past year.'} No listing between {day(old[0].listing_date)} and{' '}
        {fresh ? day(last[fresh - 1].listing_date) : 'today'} is stored yet, so the rest are old issues and say little about today's market. The IPO history build on the server fills the gap.</p>}
      <div className="ipo-tiles">
        <Tile value={checked.length ? `${up} of ${checked.length}` : dash} label="Closed above issue price" sub="on listing day" tone="ipo-up" />
        <Tile value={pct(avg, true)} label="Average listing-day close" tone={gainTone(avg)} />
        <Tile value={judged.length ? `${judged.filter((r) => r.verdict_record!.right).length} of ${judged.length}` : dash} label="Our verdict right" sub="against the listing-day close" />
        <Tile value={String(waiting)} label="Not yet checked" sub="against NSE's prices for the day" />
      </div>
      <div className="ipo-scroll">
        <table className="ipo-table ipo-table-wide" aria-label="Last listings">
          <thead><tr><th>Company</th><th>Listed</th><th>Issue ₹</th><th>Issue size</th><th>Anchor</th><th>QIB</th><th>NII</th><th>bNII</th><th>sNII</th><th>Retail</th><th>Employee</th><th>Total</th>
            <th>Bids from</th><th>Listing open</th><th>Gain at open</th><th>Listing close</th><th>Gain at close</th><th>30 days</th>
            <th title={lastDay ? `Close on ${day(lastDay)}` : undefined}>Last close</th><th>Gain to last close</th><th>Our verdict</th><th aria-label="Open" /></tr></thead>
          <tbody>{last.map((i) => {
            const s = i.subscription?.categories ?? {};
            const o = i.outcome;
            const g30 = gainOn(o?.day30_close, i.issue_price);
            return (<tr key={i.id}>
              <td className="ipo-name"><strong>{title(i)}</strong> <span className="ui-muted">{i.symbol ? i.company_name : ''}</span></td>
              <td>{o?.withdrawn ? 'Withdrawn' : day(i.listing_date)}</td><td>{rupees(i.issue_price)}</td><td>{crore(i.size_cr)}</td><td>{crore(i.anchor_cr)}</td>
              <td>{times(s.qib?.times)}</td><td>{times(s.nii?.times)}</td><td>{times(s.bnii?.times)}</td><td>{times(s.snii?.times)}</td><td>{times(s.retail?.times)}</td>
              <td>{times(s.employee?.times)}</td><td><b>{times(s.total?.times)}</b></td>
              <td className="ui-muted">{i.bid_source === 'allotment_notice' ? 'Allotment notice' : i.subscription ? 'NSE' : dash}</td>
              <td title={o?.note ?? undefined}>{rupees(o?.listing_open)}</td><td className={gainTone(o?.gain_open_pct)}>{pct(o?.gain_open_pct, true)}</td>
              <td title={o?.note ?? undefined}>{rupees(o?.listing_close)}</td><td className={gainTone(o?.gain_close_pct)}>{pct(o?.gain_close_pct, true)}</td>
              <td className={gainTone(g30)}>{pct(g30, true)}</td>
              <td title={o?.last_close_date ? `Close on ${day(o.last_close_date)}` : undefined}>{rupees(o?.last_close)}</td>
              <td className={gainTone(o?.gain_last_pct)}>{pct(o?.gain_last_pct, true)}</td>
              <td><VerdictCell r={i.verdict_record} /></td>
              <td><Button variant="ghost" size="sm" onClick={() => onOpen(i)}>Details</Button></td></tr>);
          })}</tbody></table>
      </div>
      {last.some((r) => r.verdict_record?.source === 'rebuilt') && <p className="ui-muted ipo-small">* Worked out afterwards for an issue that listed before verdicts were kept: from its closing bids, its document and the market of its own dates, without the model.</p>}
      {waiting > 0 && <p className="ui-muted ipo-small">A listing not yet checked against NSE's prices for its listing day shows {dash}: the stored daily prices are adjusted for later splits and bonuses, so they are not used on their own.</p>}
    </Panel>
  );
}

function TrackRecord({ rows, onOpen }: { rows: IpoCard[]; onOpen: (i: IpoCard) => void }) {
  const summary = useMemo(() => {
    const gains = rows.map((r) => r.outcome?.gain_close_pct).filter((v): v is number => v !== null && v !== undefined);
    if (!gains.length) return null;
    const sorted = [...gains].sort((a, b) => a - b);
    const mid = sorted.length / 2;
    return { n: gains.length, up: gains.filter((x) => x > 0).length, mean: gains.reduce((a, b) => a + b, 0) / gains.length,
      median: sorted.length % 2 ? sorted[Math.floor(mid)] : (sorted[mid - 1] + sorted[mid]) / 2 };
  }, [rows]);
  if (!rows.length) return <EmptyState>No listed issue is stored yet. The history build on the server fills this list.</EmptyState>;
  const adjusted = rows.filter((r) => r.outcome?.note).length;
  return (
    <Panel title="How listed IPOs did" note={`${rows.length} mainboard listings`}>
      {summary && <div className="ipo-tiles">
        <Tile value={`${Math.round((summary.up / summary.n) * 100)}%`} label="Listed above issue price" sub={`${summary.up} of ${summary.n}`} tone="ipo-up" />
        <Tile value={pct(summary.mean, true)} label="Average listing-day close" sub={`median ${pct(summary.median, true)}`} tone={gainTone(summary.mean)} />
      </div>}
      {summary && <p role="status" className="ipo-small">{summary.up} of {summary.n} listed above the issue price at the first day's close; average {pct(summary.mean, true)}.</p>}
      {adjusted > 0 && <p className="ui-muted ipo-small">{adjusted} listing {adjusted === 1 ? 'day is' : 'days are'} not shown yet: {adjusted === 1 ? 'it has' : 'they have'} not been checked against NSE's prices for the listing day, and the stored daily prices are adjusted for later splits and bonuses.</p>}
      <div className="ipo-scroll">
        <table className="ipo-table" aria-label="Track record"><thead><tr><th>Company</th><th>Listed</th><th>Issue ₹</th><th>QIB</th><th>NII</th><th>Retail</th><th>Total</th><th>Listing-day close</th><th>Gain at close</th><th>30 days</th><th aria-label="Open" /></tr></thead>
          <tbody>{rows.map((i) => {
            const s = i.subscription?.categories ?? {};
            const g = i.outcome?.gain_close_pct;
            const c30 = num(i.outcome?.day30_close); const ip = num(i.issue_price);
            const g30 = c30 !== null && ip ? ((c30 - ip) / ip) * 100 : null;
            return (<tr key={i.id}><td className="ipo-name"><strong>{title(i)}</strong></td><td>{i.outcome?.withdrawn ? 'Withdrawn' : day(i.listing_date)}</td><td>{rupees(i.issue_price)}</td>
              <td>{times(s.qib?.times)}</td><td>{times(s.nii?.times)}</td><td>{times(s.retail?.times)}</td><td>{times(s.total?.times)}</td>
              <td title={i.outcome?.note ?? undefined}>{rupees(i.outcome?.listing_close)}</td>
              <td className={gainTone(g)}>{pct(g, true)}</td><td className={gainTone(g30)}>{pct(g30, true)}</td>
              <td><Button variant="ghost" size="sm" onClick={() => onOpen(i)}>Details</Button></td></tr>);
          })}</tbody></table>
      </div>
    </Panel>
  );
}

export function ModelPanel({ model }: { model: ModelCard }) {
  const years = model.validation?.years ?? [];
  const tested = years.filter((y) => y.status === 'tested');
  const weights = (model.weights ?? []).slice(0, 10);
  const wsum = weights.reduce((a, w) => a + Math.abs(w.weight), 0) || 1;
  return (
    <section aria-label="IPO model" className="ipo-model">
      <Panel title={STATE[model.state] ?? model.state} note={`${model.version ?? ''}${model.built_at ? ` · built ${formatIST(model.built_at)}` : ''}`}>
        <div className="ipo-tiles">
          <Tile value={model.rows != null ? String(model.rows) : dash} label="Past IPOs learned from" sub={model.data_range ? `${day(model.data_range.from)} to ${day(model.data_range.to)}` : undefined} />
          <Tile value={model.listed_higher != null ? String(model.listed_higher) : dash} label="Of those, listed higher" />
          <Tile value={tested.length ? `${tested.filter((y) => y.passed).length} of ${tested.length}` : dash} label="Test years passed" sub="all must pass to leave learning mode" tone={tested.length && tested.every((y) => y.passed) ? 'ipo-up' : 'ipo-amber'} />
        </div>
        {model.reason && <p>{model.reason}</p>}
        {model.validation?.reason && model.validation.reason !== model.reason && <p className="ui-muted">{model.validation.reason}</p>}
        <p className="ui-muted ipo-small">To pass, the model must reach an AUC of at least 0.70 and beat the simple rule (QIB at least 10x and total at least 5x) in each test year, trained only on earlier years.</p>
      </Panel>
      <div className="ipo-cols">
        {years.length > 0 && (
          <Panel title="Tested year by year" note="trained only on earlier years">
            <div className="ipo-scroll">
              <table className="ipo-table" aria-label="Test years"><thead><tr><th>Year</th><th>Issues tested</th><th>Model AUC</th><th>Rule AUC</th><th>Apply picks</th><th>Picks listed higher</th><th>Avg gain of picks</th><th>Avg gain of all</th><th>Result</th></tr></thead>
                <tbody>{years.map((y) => (y.status !== 'tested'
                  ? <tr key={y.year}><td>{y.year}</td><td colSpan={8} className="ui-muted">Too few issues to test ({y.test_rows} in the year, {y.train_rows} before it)</td></tr>
                  : <tr key={y.year}><td>{y.year}</td><td>{y.test_rows}</td><td>{y.auc?.toFixed(2) ?? dash}</td><td>{y.rule_auc?.toFixed(2) ?? dash}</td><td>{y.apply_picks ?? dash}</td>
                    <td>{y.apply_hit_rate == null ? dash : `${Math.round(y.apply_hit_rate * 100)}%`}</td><td className={gainTone(y.apply_mean_gain_pct)}>{pct(y.apply_mean_gain_pct, true)}</td><td className={gainTone(y.all_mean_gain_pct)}>{pct(y.all_mean_gain_pct, true)}</td>
                    <td>{y.passed ? <Chip tone="positive">Pass</Chip> : <Chip tone="negative">Fail</Chip>}</td></tr>))}</tbody></table>
            </div>
          </Panel>
        )}
        {weights.length > 0 && (
          <Panel title="What moves the call most" note="share of the model's weight">
            <div className="ipo-bars">{weights.map((w) => (
              <div key={w.feature} className="ipo-bar ipo-bar-wide ipo-tip" data-tip={`${FEATURE_WORDS[w.feature] ?? w.feature.replace(/_/g, ' ')}: ${Math.round((Math.abs(w.weight) / wsum) * 100)}% of the weight, ${w.weight > 0 ? 'raises' : 'lowers'} the chance`}><span className="ipo-bar-label">{FEATURE_WORDS[w.feature] ?? w.feature.replace(/_/g, ' ')} · {w.weight > 0 ? 'raises' : 'lowers'}</span>
                <span className="ipo-bar-track"><i className={w.weight > 0 ? 'ipo-strong' : 'ipo-weak'} style={{ width: `${(Math.abs(w.weight) / wsum) * 100}%` }} /></span>
                <span className="ipo-bar-value">{Math.round((Math.abs(w.weight) / wsum) * 100)}%</span></div>))}</div>
          </Panel>
        )}
      </div>
      {model.verdict_track && <VerdictTrackPanel t={model.verdict_track} />}
      {model.forward_test && <ForwardPanel f={model.forward_test} />}
    </section>
  );
}

const DAY_CATS: [string, string][] = [['qib', 'QIB'], ['nii', 'NII'], ['retail', 'Retail'], ['total', 'Total']];

/** How a category's bids moved from one day to the next, for the hover line. */
const moved = (t: number, prev: number | null | undefined, prevDay: string) =>
  prev == null ? '' : ` (${t >= prev ? 'up' : 'down'} ${Math.abs(t - prev).toFixed(2)}x from ${prevDay})`;

/** Bids by day: one row per category, one column per bidding day, each cell a bar on a log scale with its figure; hovering a cell reads the figure and the move from the day before. */
function ByDay({ rows }: { rows: Detail['by_day'] }) {
  const last = rows.slice(-4);
  const max = Math.max(1, ...last.flatMap((r) => DAY_CATS.map(([k]) => r.categories[k]?.times ?? 0)));
  const label = (r: Detail['by_day'][number]) => day(r.day).replace(/ \d{4}$/, '');
  return (
    <div className="ipo-days" role="table" aria-label="Bids by day" style={{ '--days': last.length } as CSSProperties}>
      <div role="row" className="ipo-day ipo-day-head"><span role="columnheader" />{last.map((r) => <span role="columnheader" key={r.day}>{label(r)}</span>)}</div>
      {DAY_CATS.map(([k, name]) => (
        <div role="row" key={k} className={`ipo-day${k === 'total' ? ' ipo-day-total' : ''}`}>
          <span role="rowheader" className="ipo-day-name">{name}</span>
          {last.map((r, n) => { const t = r.categories[k]?.times; const prev = n ? last[n - 1] : null;
            const tip = t == null ? `${name} on ${label(r)}: no reading` : `${name} on ${label(r)}: ${times(t)}${prev ? moved(t, prev.categories[k]?.times, label(prev)) : ''}`;
            return <span role="cell" key={r.day} className="ipo-day-cell ipo-tip" data-tip={tip}>
              <span className="ipo-bar-track">{t != null && <i className={barTone(t)} style={{ width: `${Math.max(2, (Math.log1p(t) / Math.log1p(max)) * 100)}%` }} />}</span>
              <b>{times(t)}</b></span>; })}
        </div>
      ))}
    </div>
  );
}

function Timeline({ items }: { items: Detail['timeline'] }) {
  const today = todayIST();
  return <div className="ipo-time">{items.map((t) => <div key={t.what} className={t.date < today ? 'done' : t.date === today ? 'now' : ''}>{t.what}<b>{day(t.date)}</b></div>)}</div>;
}

const ROWS: [string, string][] = [['revenue', 'Revenue'], ['total_income', 'Total income'], ['ebitda', 'EBITDA'], ['pat', 'Profit after tax'], ['net_worth', 'Net worth'],
  ['borrowings', 'Borrowings'], ['cfo', 'Cash from operations'], ['eps_diluted', 'Diluted EPS (₹)']];

/** A period key as read from the document: FY2026, or stub / stub_2 for part-year columns (newest first). */
export function periodLabel(p: string): string {
  if (p === 'stub') return 'Part year';
  if (p === 'stub_2') return 'Earlier part year';
  const m = /^stub_(\d+)$/.exec(p);
  return m ? `Part year ${m[1]}` : p;
}

export function Results({ fin }: { fin: NonNullable<Detail['analysis']>['facts']['financials'] }) {
  const rev = fin?.revenue?.values ?? {};
  const pat = fin?.pat?.values ?? {};
  const fy = (k: string) => k.startsWith('FY');
  const bars = Object.keys(rev).filter(fy).sort();
  const shown = ROWS.filter(([k]) => fin?.[k]);
  if (!shown.length) return <p className="ui-muted ipo-small">The restated results table has not been read from the document.</p>;
  const missing = ROWS.filter(([k]) => !fin?.[k]).map(([, label]) => label);
  const cols = Array.from(new Set(shown.flatMap(([k]) => Object.keys(fin?.[k]?.values ?? {}))));
  cols.sort((a, b) => (fy(a) === fy(b) ? (fy(a) ? a.localeCompare(b) : b.localeCompare(a)) : fy(a) ? -1 : 1));
  const vals = bars.map((p) => [num(rev[p]), num(pat[p])] as const);
  const max = Math.max(1, ...vals.flatMap(([r, q]) => [Math.abs(r ?? 0), Math.abs(q ?? 0)]));
  const cell = (k: string, p: string) => { const v = num(fin?.[k]?.values?.[p]); return v == null ? dash : v.toLocaleString('en-IN', { maximumFractionDigits: k === 'eps_diluted' ? 2 : 0 }); };
  const money = (v: number | null) => (v == null ? dash : `₹${v.toLocaleString('en-IN', { maximumFractionDigits: 0 })} cr`);
  return (
    <>
      <div className={`ipo-results${bars.length ? '' : ' ipo-results-table'}`}>
        {bars.length > 0 && <div className="ipo-fin-wrap">
          <div className="ipo-fin" role="table" aria-label="Revenue and profit by year">
            {bars.map((p, n) => { const [r, q] = vals[n];
              const tip = `${p}\nRevenue ${money(r)}\nProfit after tax ${money(q)}${r && q != null ? `\nProfit margin ${((q / r) * 100).toFixed(1)}%` : ''}`;
              return (<div role="row" key={p} className="ipo-tip" data-tip={tip}><div className="ipo-fpair" aria-hidden="true">
                <i className="ipo-rev" style={{ height: `${((r ?? 0) / max) * 100}%` }} /><i className={q != null && q < 0 ? 'ipo-loss' : 'ipo-pat'} style={{ height: `${(Math.abs(q ?? 0) / max) * 100}%` }} /></div>
                <span role="rowheader">{p}</span><span role="cell" className="ipo-small">{r == null ? dash : r.toLocaleString('en-IN', { maximumFractionDigits: 0 })} · <b className={gainTone(q)}>{q == null ? dash : q.toLocaleString('en-IN', { maximumFractionDigits: 0 })}</b></span></div>); })}
          </div>
          <p className="ipo-legend ui-muted"><span><i className="ipo-rev" />Revenue</span><span><i className="ipo-pat" />Profit</span></p>
        </div>}
        <div className="ipo-scroll">
          <table className="ipo-table" aria-label="Restated results">
            <thead><tr><th>₹ crore</th>{cols.map((c) => <th key={c}>{periodLabel(c)}</th>)}<th>Page</th></tr></thead>
            <tbody>{shown.map(([k, label]) => <tr key={k}><td className="ipo-name">{label}</td>{cols.map((c) => <td key={c}>{cell(k, c)}</td>)}
              <td>{fin?.[k]?.page ?? dash}</td></tr>)}</tbody>
          </table>
        </div>
      </div>
      {missing.length > 0 && <p className="ui-muted ipo-small">Not shown because no figure passed the checks against the page: {missing.join(', ')}.</p>}
    </>
  );
}

/** One line on how the reader's questions came out, so a short list of answers is explained. */
export function ReadingLine({ r }: { r?: Reading }) {
  if (!r || !r.ai) return null;
  const parts = [`${r.checked} of ${r.asked} questions answered and checked on the page`];
  if (r.not_stated) parts.push(`${r.not_stated} not stated in the document`);
  if (r.unchecked) parts.push(`${r.unchecked} left out because the quote was not on the page given`);
  if (r.no_chapter) parts.push(`${r.no_chapter} in a chapter that was not found`);
  if (r.failed) parts.push(`${r.failed} not answered because the reader's call failed`);
  return <p className="ui-muted ipo-small">{parts.join('; ')}.</p>;
}

function Similar({ d }: { d: Detail }) {
  if (!d.similar.length) return <p className="ui-muted ipo-small">No past issue with stored bids and a checked listing day to compare yet.</p>;
  const sameSector = d.similar.filter((s) => s.match === 'sector_and_demand').length;
  const basis = d.sector
    ? sameSector ? `Same sector (${d.sector.sector}) first, then closest bids and issue size.` + (sameSector < d.similar.length ? ' Rows marked "other sector" match on bids only.' : '')
      : `No past issue in ${d.sector.sector} with stored bids yet, so these match on bids and issue size only.`
    : d.analysis
      ? "Matched on bids and issue size only, not on business: none of the listed peers named in the offer document is a company the app has a sector for."
      : "Matched on bids and issue size only, not on business: this company's sector is not known until its offer document is read.";
  return (
    <>
      <p className="ipo-small ipo-basis">{basis}{d.sector?.basis === 'peers' ? ` Sector taken from the listed peers named in the offer document (${d.sector.peers.join(', ')}).` : ''}</p>
      <div className="ipo-scroll">
        <table className="ipo-table" aria-label="Similar past issues"><thead><tr><th>Company</th><th>Sector</th><th>Listed</th><th>QIB</th><th>Total</th><th>Gain at close</th></tr></thead>
          <tbody>{d.similar.map((s) => <tr key={`${s.symbol}-${s.listing_date}`}><td className="ipo-name">{s.symbol ?? s.company_name}</td>
            <td>{s.sector ?? dash}{d.sector && s.match !== 'sector_and_demand' ? <span className="ipo-pill ipo-pill-amber ipo-pill-sm">other sector</span> : null}</td>
            <td>{day(s.listing_date)}</td><td>{times(s.qib)}</td><td>{times(s.total)}</td>
            <td className={gainTone(s.gain_close_pct)}>{pct(s.gain_close_pct, true)}</td></tr>)}</tbody></table>
      </div>
    </>
  );
}

function IpoDetail({ id, onClose }: { id: string; onClose: () => void }) {
  const [d, setD] = useState<Detail | null>(null);
  const [error, setError] = useState<unknown>(null);
  const ref = useRef<HTMLElement>(null);
  const fetchDetail = useCallback(() => { setError(null); setD(null); apiRequest<Detail>(`/ipos/${encodeURIComponent(id)}`).then(setD).catch((e: unknown) => setError(e)); }, [id]);
  useEffect(() => { fetchDetail(); }, [fetchDetail]);
  useEffect(() => { ref.current?.scrollIntoView?.({ behavior: 'smooth', block: 'start' }); }, [id]);
  const body = (() => {
    if (error) return <EmptyState action={<Button size="sm" onClick={fetchDetail}>Retry</Button>}>{error instanceof Error ? error.message : 'The detail could not be loaded.'}</EmptyState>;
    if (!d) return <p role="status" aria-busy="true">Loading…</p>;
    const derived = d.analysis?.facts?.derived ?? {};
    const counts = d.analysis ? { red: d.analysis.flags.filter((f) => f.level === 'red').length, amber: d.analysis.flags.filter((f) => f.level === 'amber').length,
      good: d.analysis.flags.filter((f) => f.level === 'good').length } : null;
    const read = d.documents.find((x) => x.status === 'read');
    return (
      <>
        <div className="ipo-sech"><h2>{title(d)} · full analysis</h2>
          <span className="ipo-cnt">{d.company_name}{d.sector ? ` · ${d.sector.sector}` : ''}{read ? ` · ${read.kind.toUpperCase()} read${read.pages ? `, ${read.pages} pages` : ''}` : ''}{d.subscription ? ` · bids ${formatIST(d.subscription.taken_at)}` : ''}</span>
          <Button variant="ghost" size="sm" onClick={onClose}>Close</Button></div>
        <dl className="ipo-facts ipo-facts-wide">
          <div><dt>Price band</dt><dd>{band(d)}</dd></div><div><dt>Lot</dt><dd>{d.lot_size ?? dash}</dd></div><div><dt>Issue size</dt><dd>{crore(d.size_cr)}</dd></div>
          <div><dt>Anchor</dt><dd>{crore(d.anchor_cr)}</dd></div>
        </dl>
        <div className="ipo-top">
          <VerdictBlock v={d.verdict} big />
          <div className="ipo-stack">
            <section className="ipo-sub" aria-label="Bids by day">
              <div className="ipo-sech"><h3>Bids by day</h3><span className="ipo-cnt">times the shares on offer</span></div>
              {d.by_day.length > 0 ? <ByDay rows={d.by_day} /> : <p className="ui-muted ipo-small">No daily bid reading stored yet.</p>}
              {d.timeline.length > 0 && <Timeline items={d.timeline} />}
            </section>
            <section className="ipo-sub" aria-label="Bids by category"><div className="ipo-sech"><h3>Bids by category</h3><span className="ipo-cnt">latest reading</span></div><CategoryBars sub={d.subscription} /></section>
            <section className="ipo-sub" aria-label="Similar past issues">
              <div className="ipo-sech"><h3>Similar past issues</h3><span className="ipo-cnt">{d.sector ? 'by sector, bids and size' : 'by bids and size'}</span></div>
              <Similar d={d} />
            </section>
          </div>
        </div>
        <section className="ipo-sub" aria-label="Restated results">
          <div className="ipo-sech"><h3>Restated results</h3><span className="ipo-cnt">₹ crore, as restated in the offer document</span></div>
          {d.analysis ? <Results fin={d.analysis.facts.financials} /> : <p className="ui-muted ipo-small">Shown once the offer document is read.</p>}
          {d.analysis && <dl className="ipo-facts">
            <div><dt>Revenue growth a year</dt><dd>{pct(derived.revenue_cagr_pct as number | null)}</dd></div>
            <div><dt>Profit margin (latest)</dt><dd>{pct(derived.pat_margin_pct as number | null)}</dd></div>
            <div><dt>Return on net worth</dt><dd>{pct(derived.roe_pct as number | null)}</dd></div>
            <div><dt>Debt to net worth</dt><dd>{derived.debt_to_net_worth == null ? dash : String(derived.debt_to_net_worth)}</dd></div>
            <div><dt>Issue P/E</dt><dd>{derived.issue_pe == null ? dash : String(derived.issue_pe)}{derived.issue_pe_post != null ? ` (${derived.issue_pe_post} after the issue)` : ''}</dd></div>
          </dl>}
        </section>
        <section className="ipo-sub" aria-label="Offer document">
          <div className="ipo-sech"><h3>Key points from the offer document</h3>{counts && <span className="ipo-cnt">{counts.red} red · {counts.amber} amber · {counts.good} good</span>}</div>
          <QualityBlock q={d.quality ?? d.verdict?.quality} full />
          <DocumentSummary s={d.doc_summary} full />
          {d.analysis ? (
            <>
              <p className="ui-muted ipo-small">Read from the {d.analysis.document_kind.toUpperCase()} on {formatIST(d.analysis.built_at)}{d.analysis.ai_model ? `; answers checked against the page they quote (${d.analysis.ai_model})` : '; numbers read by code only'}.</p>
              <ReadingLine r={d.analysis.reading} />
              {d.analysis.flags.length > 0 ? <FlagGroups flags={d.analysis.flags} /> : <p className="ui-muted ipo-small">The document reader found no flags.</p>}
              {d.analysis.key_points.length > 0 && (
                <details open><summary>Answers from the document ({d.analysis.key_points.length})</summary>
                  <ul className="ipo-points ipo-flow">{d.analysis.key_points.map((k) => <li key={k.id}><strong>{k.question}</strong><span>{k.summary}</span>
                    {k.quote && <blockquote>“{k.quote}”{k.page ? ` (page ${k.page})` : ''}</blockquote>}</li>)}</ul></details>
              )}
              {d.analysis.changes_from_draft && d.analysis.changes_from_draft.length > 0 && (
                <details><summary>What changed from the DRHP to the RHP ({d.analysis.changes_from_draft.length})</summary>
                  <ul className="ipo-reasons">{d.analysis.changes_from_draft.map((c) => <li key={c.what}>{c.what.replace(/[._]/g, ' ')}: {String(c.draft ?? dash)} → {String(c.red_herring ?? dash)}</li>)}</ul></details>
              )}
            </>
          ) : <p className="ui-muted">{d.documents.length ? 'The offer document is stored but has not been read yet.' : 'No offer document is stored for this issue yet.'}</p>}
          <InvestorNotes n={d.doc_summary?.investor} />
          {d.documents.length > 0 && <ul className="ipo-docs">{d.documents.map((x) => <li key={x.url}><a href={x.url} target="_blank" rel="noreferrer noopener">{x.kind.toUpperCase()}</a>
            <span className="ui-muted"> {x.status}{x.pages ? ` · ${x.pages} pages` : ''}</span></li>)}</ul>}
        </section>
        <p className="ipo-note">Grey market premium is not used: it has no official source. Retail allotment chance assumes one lot per PAN.</p>
        <p className="ui-muted ipo-disclaimer">{d.disclaimer}</p>
      </>
    );
  })();
  return <section ref={ref} className="ipo-sec ipo-detail" aria-label="Full analysis">{body}</section>;
}

import { useCallback, useEffect, useMemo, useState } from 'react';
import { apiRequest } from '../api';
import { Banner, Button, Chip, EmptyState, Sheet, Tabs } from '../components/ui/kit';
import { formatIST } from '../lib/format';
import './ipos.css';

/* Shapes of GET /ipos and GET /ipos/{id}. Every number can be missing; a missing number shows as "—", never as zero. */
type Cat = { times?: number | null; offered?: number | null; bid?: number | null; applications?: number | null };
type Subscription = { taken_at: string; source: string; is_final: boolean; categories: Record<string, Cat> } | null;
type Flag = { level: 'red' | 'amber' | 'good'; code: string; text: string; page: number | null };
type Decision = { verdict: 'apply' | 'apply_small' | 'skip' | null; allotment_chance: number | null; expected_value: string | null; reasons: string[] };
type Verdict = {
  model_state: string; as_of: string | null; early: boolean | null; held_reason: string | null; p_higher: number | null; expected_gain_pct: number | null;
  rule: { passes: boolean; text: string } | null; decision: Decision | null; lot_value?: string | null;
};
type Outcome = { gain_open_pct: number | null; gain_close_pct: number | null; withdrawn: boolean; day30_close: string | null; listing_close: string | null; note?: string | null } | null;
export type IpoCard = {
  id: string; symbol: string | null; company_name: string; status: string; board: string; open_date: string | null; close_date: string | null; listing_date: string | null;
  price_low: string | null; price_high: string | null; issue_price: string | null; lot_size: number | null; size_cr: string | null; anchor_cr: string | null;
  subscription: Subscription; flag_counts: Record<'red' | 'amber' | 'good', number> | null; top_flags: Flag[]; verdict: Verdict | null; outcome: Outcome;
};
type YearTest = { year: number; status: string; train_rows: number; test_rows: number; auc?: number; rule_auc?: number; base_rate?: number; apply_picks?: number;
  apply_hit_rate?: number | null; apply_mean_gain_pct?: number | null; all_mean_gain_pct?: number; passed?: boolean };
type ModelCard = { state: string; reason?: string | null; version?: string; built_at?: string; rows?: number; listed_higher?: number; data_range?: { from: string; to: string } | null;
  validation: { years: YearTest[]; passed: boolean; reason: string | null } | null; weights?: { feature: string; weight: number }[] | null };
type PageResp = { groups: Record<'open' | 'upcoming' | 'drhp_filed' | 'listed', IpoCard[]>; model: ModelCard;
  sources: { nse_enabled: boolean; watch_enabled?: boolean; last_bid_reading: string | null; ai_reader: boolean }; disclaimer: string;
  totals?: { drhp_filed: number; listed: number } };
type KeyPoint = { id: string; question: string; answer: string; summary: string; quote: string; page: number | null };
type Detail = IpoCard & {
  by_day: ({ day: string } & NonNullable<Subscription>)[]; timeline: { what: string; date: string }[];
  documents: { kind: string; url: string; status: string; pages: number | null; error: string | null }[];
  analysis: { document_kind: string; built_at: string; ai_model: string | null; flags: Flag[]; key_points: KeyPoint[];
    facts: { derived?: Record<string, number | boolean | string | null> }; changes_from_draft?: { what: string; draft: unknown; red_herring: unknown; page: number | null }[] } | null;
  similar: { symbol: string | null; company_name: string; listing_date: string | null; qib: number | null; total: number | null; gain_close_pct: number | null }[];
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

export function IposPage() {
  const [data, setData] = useState<PageResp | null>(cache);
  const [error, setError] = useState<unknown>(null);
  const [tab, setTab] = useState('open');
  const [selected, setSelected] = useState<IpoCard | null>(null);
  const load = useCallback(() => { setError(null); apiRequest<PageResp>('/ipos').then((r) => { cache = r; setData(r); }).catch((e: unknown) => setError(e)); }, []);
  useEffect(() => { if (!cache) load(); }, [load]);

  const g = data?.groups;
  const tabs = [
    { id: 'open', label: 'Open now', count: g?.open.length ?? 0 }, { id: 'upcoming', label: 'Upcoming', count: g?.upcoming.length ?? 0 },
    { id: 'drhp_filed', label: 'DRHP filed', count: data?.totals?.drhp_filed ?? g?.drhp_filed.length ?? 0 }, { id: 'listed', label: 'Track record', count: data?.totals?.listed ?? g?.listed.length ?? 0 }, { id: 'model', label: 'Model' },
  ];
  if (error && !data) return <EmptyState action={<Button size="sm" onClick={load}>Retry</Button>}>{error instanceof Error ? error.message : 'The IPO page could not be loaded.'}</EmptyState>;
  if (!data) return <p role="status" aria-busy="true">Loading IPOs…</p>;
  const learning = data.model.state !== 'passed';
  return (
    <section aria-label="IPOs" className="ipo-page">
      <header className="ipo-head">
        <p className="ui-muted">Mainboard issues on NSE. Bids are read from the exchange during bidding; listing-day prices are as traded on NSE that day.
          {data.sources.last_bid_reading ? ` Last bid reading ${formatIST(data.sources.last_bid_reading)}.` : ' No bid reading stored yet.'}</p>
        <Chip tone={data.model.state === 'passed' ? 'positive' : 'caution'} title={data.model.reason ?? undefined}>{data.model.state === 'passed' ? 'Model passed' : data.model.state === 'learning' ? 'Learning mode' : 'Model not trained'}</Chip>
      </header>
      {!data.sources.nse_enabled && <Banner tone="info">Exchange reading is switched off on the server, so the lists only change when the history build runs.</Banner>}
      {data.sources.nse_enabled && data.sources.watch_enabled === false && <Banner tone="info">The IPO watch is switched off on the server (IPO_WATCH_ENABLED), so open issues are only read when the refresh script runs.</Banner>}
      {learning && <Banner tone="caution">The model has not passed its yearly tests yet. Verdicts below are for reading only and are labelled that way.</Banner>}
      <Tabs label="IPO lists" items={tabs} active={tab} onChange={setTab} />
      {tab === 'open' && (g!.open.length ? <div className="ipo-grid">{g!.open.map((i) => <OpenCard key={i.id} issue={i} onOpen={() => setSelected(i)} />)}</div>
        : <EmptyState>No mainboard issue is open for bidding right now.</EmptyState>)}
      {tab === 'upcoming' && <SimpleList rows={g!.upcoming} empty="No upcoming mainboard issue is stored." onOpen={setSelected} cols={['Opens', 'Price band', 'Size']}
        cells={(i) => [day(i.open_date), band(i), crore(i.size_cr)]} />}
      {tab === 'drhp_filed' && <SimpleList rows={g!.drhp_filed} empty="No draft offer document is stored yet." onOpen={setSelected} cols={['Document flags', 'Size']}
        cells={(i) => [flagText(i), crore(i.size_cr)]} />}
      {tab === 'listed' && <TrackRecord rows={g!.listed} onOpen={setSelected} />}
      {tab === 'model' && <ModelPanel model={data.model} />}
      <p className="ui-muted ipo-disclaimer">{data.disclaimer} A number that is not stored shows as {dash}.</p>
      <Sheet open={selected !== null} onClose={() => setSelected(null)} title={selected ? `${title(selected)} · ${selected.company_name}` : ''}>{selected && <IpoDetail id={selected.id} />}</Sheet>
    </section>
  );
}

function flagText(i: IpoCard): string {
  if (!i.flag_counts) return 'Not read yet';
  const { red, amber, good } = i.flag_counts;
  return `${red} red · ${amber} amber · ${good} good`;
}

export function VerdictBlock({ v }: { v: Verdict | null }) {
  if (!v) return null;
  if (v.held_reason) return <div className="ipo-verdict ipo-held" role="status"><strong>No verdict</strong><span>{v.held_reason}</span></div>;
  const d = v.decision;
  const meta = d?.verdict ? VERDICT[d.verdict] : null;
  return (
    <div className="ipo-verdict">
      <div className="ipo-verdict-top">
        {meta ? <Chip tone={meta.tone}>{meta.label}</Chip> : <Chip tone="neutral">No verdict</Chip>}
        {v.model_state !== 'passed' && meta && <Chip tone="caution" title="The model has not passed its yearly tests">For reading only</Chip>}
        {v.early && <Chip tone="info" title="Final bids arrive after 3 PM IST on the last day">Early reading</Chip>}
      </div>
      <dl className="ipo-facts">
        <div><dt>Chance of listing higher</dt><dd>{v.p_higher === null ? dash : `${Math.round(v.p_higher * 100)}%`}</dd></div>
        <div><dt>Expected listing gain</dt><dd>{pct(v.expected_gain_pct, true)}</dd></div>
        <div><dt>Retail allotment chance</dt><dd>{d?.allotment_chance == null ? dash : `${Math.round(d.allotment_chance * 100)}%`}</dd></div>
        <div><dt>Expected value per lot</dt><dd>{rupees(d?.expected_value)}</dd></div>
      </dl>
      {d && d.reasons.length > 0 && <ul className="ipo-reasons">{d.reasons.map((r) => <li key={r}>{r}</li>)}</ul>}
      {v.rule && <p className="ui-muted">{v.rule.text}</p>}
    </div>
  );
}

export function CategoryBars({ sub }: { sub: Subscription }) {
  if (!sub) return <p className="ui-muted">No category bids stored yet.</p>;
  const rows = CAT_ROWS.filter(([k]) => sub.categories[k] !== undefined);
  const max = Math.max(1, ...rows.map(([k]) => sub.categories[k]?.times ?? 0));
  return (
    <div className="ipo-bars" role="table" aria-label="Times subscribed by category">
      {rows.map(([k, label]) => {
        const t = sub.categories[k]?.times;
        return (
          <div role="row" key={k} className={k === 'total' ? 'ipo-bar ipo-bar-total' : 'ipo-bar'}>
            <span role="cell" className="ipo-bar-label">{label.trim()}</span>
            <span role="cell" className="ipo-bar-track">{t != null && <i ref={(el) => el?.style.setProperty('--w', `${Math.max(2, (Math.log1p(t) / Math.log1p(max)) * 100)}%`)} />}</span>
            <span role="cell" className="ipo-bar-value">{times(t)}</span>
          </div>
        );
      })}
      <p className="ui-muted ipo-bars-note">{sub.is_final ? 'Final bids' : 'Latest reading'} · {formatIST(sub.taken_at)} · source {sub.source === 'allotment_notice' ? 'basis of allotment notice' : 'NSE'}</p>
    </div>
  );
}

function OpenCard({ issue: i, onOpen }: { issue: IpoCard; onOpen: () => void }) {
  return (
    <article className="ui-card ipo-card" aria-label={`${title(i)} IPO`}>
      <header><h3>{title(i)}</h3><span className="ui-muted">{i.company_name}</span></header>
      <dl className="ipo-facts">
        <div><dt>Price band</dt><dd>{band(i)}</dd></div>
        <div><dt>Lot</dt><dd>{i.lot_size ?? dash}{i.lot_size ? ' shares' : ''}</dd></div>
        <div><dt>Issue size</dt><dd>{crore(i.size_cr)}</dd></div>
        <div><dt>Anchor</dt><dd>{crore(i.anchor_cr)}</dd></div>
        <div><dt>Bidding</dt><dd>{day(i.open_date)} to {day(i.close_date)}</dd></div>
      </dl>
      <VerdictBlock v={i.verdict} />
      <CategoryBars sub={i.subscription} />
      {i.top_flags.length > 0 ? <ul className="ipo-flags">{i.top_flags.map((f) => <li key={f.code} className={`ipo-flag ipo-flag-${f.level}`}>{f.text}</li>)}</ul>
        : <p className="ui-muted">{i.flag_counts ? 'The document reader found no flags.' : 'The offer document has not been read yet.'}</p>}
      <Button variant="primary" size="sm" onClick={onOpen}>Open full analysis</Button>
    </article>
  );
}

function SimpleList({ rows, cols, cells, empty, onOpen }: { rows: IpoCard[]; cols: string[]; cells: (i: IpoCard) => string[]; empty: string; onOpen: (i: IpoCard) => void }) {
  if (!rows.length) return <EmptyState>{empty}</EmptyState>;
  return (
    <table className="ipo-table"><thead><tr><th>Company</th>{cols.map((c) => <th key={c}>{c}</th>)}<th aria-label="Open" /></tr></thead>
      <tbody>{rows.map((i) => <tr key={i.id}><td><strong>{title(i)}</strong> <span className="ui-muted">{i.symbol ? i.company_name : ''}</span></td>
        {cells(i).map((c, n) => <td key={cols[n]}>{c}</td>)}<td><Button variant="ghost" size="sm" onClick={() => onOpen(i)}>Details</Button></td></tr>)}</tbody></table>
  );
}

function TrackRecord({ rows, onOpen }: { rows: IpoCard[]; onOpen: (i: IpoCard) => void }) {
  const summary = useMemo(() => {
    const gains = rows.map((r) => r.outcome?.gain_close_pct).filter((v): v is number => v !== null && v !== undefined);
    return gains.length ? { n: gains.length, up: gains.filter((x) => x > 0).length, mean: gains.reduce((a, b) => a + b, 0) / gains.length } : null;
  }, [rows]);
  if (!rows.length) return <EmptyState>No listed issue is stored yet. The history build on the server fills this list.</EmptyState>;
  const adjusted = rows.filter((r) => r.outcome?.note).length;
  return (
    <>
      {summary && <p role="status">{summary.up} of {summary.n} listed above the issue price at the first day's close; average {pct(summary.mean, true)}.</p>}
      {adjusted > 0 && <p className="ui-muted">{adjusted} listing {adjusted === 1 ? 'day is' : 'days are'} not shown: the stored daily prices for {adjusted === 1 ? 'that stock are' : 'those stocks are'} adjusted for a later split or bonus.</p>}
      <table className="ipo-table" aria-label="Track record"><thead><tr><th>Company</th><th>Listed</th><th>Issue price</th><th>QIB</th><th>Total</th><th>Listing-day close</th><th>Gain at close</th><th aria-label="Open" /></tr></thead>
        <tbody>{rows.map((i) => {
          const s = i.subscription?.categories ?? {};
          const g = i.outcome?.gain_close_pct;
          return (<tr key={i.id}><td><strong>{title(i)}</strong></td><td>{i.outcome?.withdrawn ? 'Withdrawn' : day(i.listing_date)}</td><td>{rupees(i.issue_price)}</td>
            <td>{times(s.qib?.times)}</td><td>{times(s.total?.times)}</td><td title={i.outcome?.note ?? undefined}>{rupees(i.outcome?.listing_close)}</td>
            <td className={g == null ? '' : g > 0 ? 'ipo-up' : 'ipo-down'}>{pct(g, true)}</td><td><Button variant="ghost" size="sm" onClick={() => onOpen(i)}>Details</Button></td></tr>);
        })}</tbody></table>
    </>
  );
}

export function ModelPanel({ model }: { model: ModelCard }) {
  const years = model.validation?.years ?? [];
  return (
    <section aria-label="IPO model" className="ipo-model">
      <h3>{STATE[model.state] ?? model.state}</h3>
      {model.reason && <p>{model.reason}</p>}
      {model.validation?.reason && model.validation.reason !== model.reason && <p className="ui-muted">{model.validation.reason}</p>}
      <p className="ui-muted">{model.version ?? ''}{model.built_at ? ` · built ${formatIST(model.built_at)}` : ''}{model.rows != null ? ` · ${model.rows} listed issues, ${model.listed_higher ?? 0} listed higher` : ''}
        {model.data_range ? ` · ${day(model.data_range.from)} to ${day(model.data_range.to)}` : ''}</p>
      <p className="ui-muted">To pass, the model must reach an AUC of at least 0.70 and beat the simple rule (QIB at least 10x and total at least 5x) in each test year, trained only on earlier years.</p>
      {years.length > 0 && (
        <table className="ipo-table" aria-label="Test years"><thead><tr><th>Year</th><th>Issues tested</th><th>Model AUC</th><th>Rule AUC</th><th>Apply picks</th><th>Picks listed higher</th><th>Avg gain of picks</th><th>Avg gain of all</th><th>Result</th></tr></thead>
          <tbody>{years.map((y) => (y.status !== 'tested'
            ? <tr key={y.year}><td>{y.year}</td><td colSpan={8} className="ui-muted">Too few issues to test ({y.test_rows} in the year, {y.train_rows} before it)</td></tr>
            : <tr key={y.year}><td>{y.year}</td><td>{y.test_rows}</td><td>{y.auc?.toFixed(2) ?? dash}</td><td>{y.rule_auc?.toFixed(2) ?? dash}</td><td>{y.apply_picks ?? dash}</td>
              <td>{y.apply_hit_rate == null ? dash : `${Math.round(y.apply_hit_rate * 100)}%`}</td><td>{pct(y.apply_mean_gain_pct, true)}</td><td>{pct(y.all_mean_gain_pct, true)}</td>
              <td>{y.passed ? <Chip tone="positive">Pass</Chip> : <Chip tone="negative">Fail</Chip>}</td></tr>))}</tbody></table>
      )}
      {model.weights && model.weights.length > 0 && (
        <details><summary>What the model leans on</summary>
          <ul className="ipo-weights">{model.weights.slice(0, 10).map((w) => <li key={w.feature}>{FEATURE_WORDS[w.feature] ?? w.feature.replace(/_/g, ' ')}: {w.weight > 0 ? 'raises' : 'lowers'} the chance ({w.weight.toFixed(2)})</li>)}</ul>
        </details>
      )}
    </section>
  );
}

function IpoDetail({ id }: { id: string }) {
  const [d, setD] = useState<Detail | null>(null);
  const [error, setError] = useState<unknown>(null);
  const fetchDetail = useCallback(() => { setError(null); setD(null); apiRequest<Detail>(`/ipos/${encodeURIComponent(id)}`).then(setD).catch((e: unknown) => setError(e)); }, [id]);
  useEffect(() => { fetchDetail(); }, [fetchDetail]);
  if (error) return <EmptyState action={<Button size="sm" onClick={fetchDetail}>Retry</Button>}>{error instanceof Error ? error.message : 'The detail could not be loaded.'}</EmptyState>;
  if (!d) return <p role="status" aria-busy="true">Loading…</p>;
  const derived = d.analysis?.facts?.derived ?? {};
  return (
    <div className="ipo-detail">
      <dl className="ipo-facts">
        <div><dt>Price band</dt><dd>{band(d)}</dd></div><div><dt>Lot</dt><dd>{d.lot_size ?? dash}</dd></div><div><dt>Issue size</dt><dd>{crore(d.size_cr)}</dd></div>
        <div><dt>Anchor</dt><dd>{crore(d.anchor_cr)}</dd></div>
        {d.timeline.map((t) => <div key={t.what}><dt>{t.what}</dt><dd>{day(t.date)}</dd></div>)}
      </dl>
      <VerdictBlock v={d.verdict} />
      <h4>Bids by category</h4>
      <CategoryBars sub={d.subscription} />
      {d.by_day.length > 1 && (
        <table className="ipo-table" aria-label="Bids by day"><thead><tr><th>Day</th><th>QIB</th><th>NII</th><th>Retail</th><th>Total</th></tr></thead>
          <tbody>{d.by_day.map((r) => <tr key={r.day}><td>{day(r.day)}</td><td>{times(r.categories.qib?.times)}</td><td>{times(r.categories.nii?.times)}</td><td>{times(r.categories.retail?.times)}</td><td>{times(r.categories.total?.times)}</td></tr>)}</tbody></table>
      )}
      <h4>Offer document</h4>
      {d.analysis ? (
        <>
          <p className="ui-muted">Read from the {d.analysis.document_kind.toUpperCase()} on {formatIST(d.analysis.built_at)}{d.analysis.ai_model ? `; answers checked against the page they quote (${d.analysis.ai_model})` : '; numbers read by code only'}.</p>
          <dl className="ipo-facts">
            <div><dt>Revenue growth a year</dt><dd>{pct(derived.revenue_cagr_pct as number | null)}</dd></div>
            <div><dt>Profit margin (latest)</dt><dd>{pct(derived.pat_margin_pct as number | null)}</dd></div>
            <div><dt>Return on net worth</dt><dd>{pct(derived.roe_pct as number | null)}</dd></div>
            <div><dt>Debt to net worth</dt><dd>{derived.debt_to_net_worth == null ? dash : String(derived.debt_to_net_worth)}</dd></div>
            <div><dt>Issue P/E</dt><dd>{derived.issue_pe == null ? dash : String(derived.issue_pe)}</dd></div>
          </dl>
          {d.analysis.flags.length > 0 && <ul className="ipo-flags">{d.analysis.flags.map((f) => <li key={f.code} className={`ipo-flag ipo-flag-${f.level}`}>{f.text}{f.page ? <span className="ui-muted"> (page {f.page})</span> : null}</li>)}</ul>}
          {d.analysis.key_points.length > 0 && (
            <details open><summary>Key points ({d.analysis.key_points.length})</summary>
              <ul className="ipo-points">{d.analysis.key_points.map((k) => <li key={k.id}><strong>{k.question}</strong><span>{k.summary}</span>
                {k.quote && <blockquote>“{k.quote}”{k.page ? ` (page ${k.page})` : ''}</blockquote>}</li>)}</ul></details>
          )}
          {d.analysis.changes_from_draft && d.analysis.changes_from_draft.length > 0 && (
            <details><summary>Changes from the draft ({d.analysis.changes_from_draft.length})</summary>
              <ul>{d.analysis.changes_from_draft.map((c) => <li key={c.what}>{c.what.replace(/[._]/g, ' ')}: {String(c.draft ?? dash)} → {String(c.red_herring ?? dash)}</li>)}</ul></details>
          )}
        </>
      ) : <p className="ui-muted">{d.documents.length ? 'The offer document is stored but has not been read yet.' : 'No offer document is stored for this issue yet.'}</p>}
      {d.documents.length > 0 && <ul className="ipo-docs">{d.documents.map((x) => <li key={x.url}><a href={x.url} target="_blank" rel="noreferrer noopener">{x.kind.toUpperCase()}</a>
        <span className="ui-muted"> {x.status}{x.pages ? ` · ${x.pages} pages` : ''}</span></li>)}</ul>}
      {d.similar.length > 0 && (
        <>
          <h4>Similar past issues</h4>
          <table className="ipo-table" aria-label="Similar past issues"><thead><tr><th>Company</th><th>Listed</th><th>QIB</th><th>Total</th><th>Gain at close</th></tr></thead>
            <tbody>{d.similar.map((s) => <tr key={`${s.symbol}-${s.listing_date}`}><td>{s.symbol ?? s.company_name}</td><td>{day(s.listing_date)}</td><td>{times(s.qib)}</td><td>{times(s.total)}</td>
              <td className={s.gain_close_pct == null ? '' : s.gain_close_pct > 0 ? 'ipo-up' : 'ipo-down'}>{pct(s.gain_close_pct, true)}</td></tr>)}</tbody></table>
        </>
      )}
      <p className="ui-muted ipo-disclaimer">{d.disclaimer}</p>
    </div>
  );
}

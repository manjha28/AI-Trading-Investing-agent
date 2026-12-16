import { useEffect, useMemo, useState, type KeyboardEvent } from 'react';
import { ApiRequestError, apiRequest } from '../api';
import { formatChange } from '../lib/formatChange';
import { formatMoney } from '../lib/formatMoney';
import { CandleChart, sessionCloseForVenue } from '../components/CandleChart';
import type {
  AiAnalysis, AiStatus, NewsHighlight, NewsHighlights, ShareholdingHistory, AiValuationView, Shareholding, Valuation, ValuationMetric, Brief, FundamentalPeriod, HorizonKey, Instrument, QualityItem,
  SentimentAggregate, SentimentEvent, SentimentHistoryPoint,
} from './researchTypes';
import { formatIST } from '../lib/formatIST';

const HORIZON_LABEL: Record<HorizonKey, string> = { swing: 'Swing', positional: 'Positional', long_term: 'Long-term' };
const TABS = ['Summary', 'Fundamentals', 'Technicals', 'News', 'Evidence'] as const;
type Tab = (typeof TABS)[number];

export function plainText(value: string | null | undefined): string {
  if (!value) return '';
  const doc = new DOMParser().parseFromString(value, 'text/html');
  doc.querySelectorAll('script,style').forEach((node) => node.remove());
  return (doc.body.textContent ?? '').replace(/\s+/g, ' ').trim();
}

const num = (value: string | number | null | undefined, digits = 2) => {
  if (value === null || value === undefined || value === '') return '—';
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed.toLocaleString('en-IN', { maximumFractionDigits: digits }) : '—';
};
const tone = (score: number | null) => score === null ? 'none' : score >= 65 ? 'good' : score >= 45 ? 'mid' : 'bad';
const ist = (value: string | null | undefined) => formatIST(value);
const words = (value: string) => value.replaceAll('_', ' ');
const REC_TEXT: Record<string, string> = {
  BUY: 'Buy-leaning', HOLD: 'Hold', AVOID: 'Avoid', WAIT: 'Wait', INSUFFICIENT_EVIDENCE: 'Insufficient evidence',
};

function Reasons({ title, items, kind }: { title: string; items: string[]; kind: 'block' | 'warn' | 'info' }) {
  if (!items.length) return null;
  return <div className={`rt-reasons rt-reasons-${kind}`}><strong>{title}</strong><ul>{items.map((item) => <li key={item}>{item}</li>)}</ul></div>;
}

function freshness(brief: Brief): { label: string; level: 'good' | 'mid' | 'bad' } {
  const t = brief.sections.technicals;
  if (t.status === 'illustrative') return { label: 'Synthetic data', level: 'bad' };
  if (t.status === 'stale') return { label: `Price data stale${t.latest_bar ? ` · last bar ${t.latest_bar.slice(0, 10)}` : ''}`, level: 'bad' };
  if (t.status === 'unavailable' || t.status === 'insufficient_history') return { label: 'Price history unavailable', level: 'bad' };
  return { label: `Price data current${t.latest_bar ? ` · ${t.latest_bar.slice(0, 10)}` : ''}`, level: 'good' };
}

// Third item: true for monetary totals shown in compact units; EPS, margins and share counts keep their own units.
const STATEMENT_ROWS: [string, string, boolean][] = [
  ['revenue', 'Revenue', true], ['net_income', 'Net income', true], ['eps', 'EPS (per share)', false], ['operating_margin', 'Operating margin (%)', false],
  ['total_assets', 'Total assets', true], ['total_liabilities', 'Total liabilities', true], ['total_equity', 'Total equity', true],
  ['operating_cash_flow', 'Operating cash flow', true], ['free_cash_flow', 'Free cash flow', true], ['total_debt', 'Total debt', true], ['shares_outstanding', 'Shares outstanding (count)', false],
];

function StatementsTable({ brief }: { brief: Brief }) {
  const [kind, setKind] = useState<'annual' | 'quarterly'>('annual');
  const periods: FundamentalPeriod[] = brief.sections.fundamentals.periods
    .filter((p) => p.period_type === kind).sort((a, b) => b.period_end.localeCompare(a.period_end)).slice(0, 6);
  const trend = new Map(brief.sections.financials_trend.periods.filter((p) => p.period_type === kind).map((p) => [p.period_end, p]));
  const currencies = [...new Set(periods.map((p) => p.currency))];
  return <div>
    <div className="rt-toolbar">
      <div className="rt-seg" role="group" aria-label="Statement frequency">
        {(['annual', 'quarterly'] as const).map((k) => <button key={k} type="button" aria-pressed={kind === k} className={kind === k ? 'active' : ''} onClick={() => setKind(k)}>{k === 'annual' ? 'Annual' : 'Quarterly'}</button>)}
      </div>
      <small>Currency from provider metadata: {currencies.join(', ') || '—'}. Monetary totals are in compact Indian units (K, L, Cr, Lakh Cr) only when the currency is INR; other currencies are shown in full. Stored values are unchanged (hover a cell to see the raw value). “—” means not stored.</small>
    </div>
    {periods.length === 0 ? <p className="rt-empty">No {kind} periods are stored for this instrument.</p> : <div className="rt-table-wrap"><table className="rt-table rt-fin">
      <thead><tr><th>Line item</th>{periods.map((p) => <th key={p.period_end}>{p.period_end}{p.stale && <span className="rt-stale"> stale</span>}</th>)}</tr></thead>
      <tbody>
        {STATEMENT_ROWS.map(([key, label, money]) => <tr key={key}><th scope="row">{label}</th>{periods.map((p) => {
          const raw = p.values[key]?.value ?? null;
          if (key === 'shares_outstanding' && raw !== null && Number(raw) === 0) return <td key={p.period_end}>—</td>;
          return <td key={p.period_end} title={raw === null ? undefined : `Stored value: ${raw}${p.values[key]?.source ? ` · filled from ${p.values[key]?.source}${p.values[key]?.basis ? ` (${p.values[key]?.basis})` : ''}${p.values[key]?.derived ? ', derived' : ''}` : ''}`}>{money ? formatMoney(raw, p.currency) : num(raw, 2)}</td>;
        })}</tr>)}
        <tr className="rt-subhead"><th colSpan={periods.length + 1}>Year-on-year growth</th></tr>
        {(['revenue', 'net_income', 'eps', 'free_cash_flow'] as const).map((key) => <tr key={`g-${key}`}><th scope="row">{words(key)}</th>{periods.map((p) => {
          const view = formatChange(trend.get(p.period_end)?.values[key], { money: key !== 'eps', currency: p.currency });
          return <td key={p.period_end} className={view.tone === 'pos' ? 'rt-pos' : view.tone === 'neg' ? 'rt-neg' : ''}>
            {view.text}{view.detail && <small className="rt-change-detail">{view.detail}</small>}</td>;
        })}</tr>)}
      </tbody>
    </table></div>}
  </div>;
}

type HistoryBars = { bars: { timestamp: string; open: string; high: string; low: string; close: string; volume: string; source?: string }[] };

function TechnicalChart({ instrument, refreshKey }: { instrument: Instrument; refreshKey?: string }) {
  const [state, setState] = useState<{ status: 'loading' | 'ready' | 'error'; bars: HistoryBars['bars']; error?: string }>({ status: 'loading', bars: [] });
  useEffect(() => {
    let active = true;
    setState({ status: 'loading', bars: [] });
    const end = new Date();
    const start = new Date(end.getTime() - 420 * 86_400_000);
    const query = new URLSearchParams({ interval: '1d', start: start.toISOString(), end: end.toISOString(), limit: '300' });
    apiRequest<HistoryBars>(`/market-data/instruments/${instrument.id}/history?${query}`)
      .then((result) => { if (active) setState({ status: 'ready', bars: result.bars }); })
      .catch((error: Error) => { if (active) setState({ status: 'error', bars: [], error: error.message }); });
    return () => { active = false; };
  }, [instrument.id, refreshKey]);
  if (state.status === 'loading') return <div className="rt-skeleton" aria-busy="true">Loading stored daily bars…</div>;
  if (state.status === 'error') return <p className="rt-empty" role="alert">Chart unavailable: {state.error}</p>;
  if (!state.bars.length) return <p className="rt-empty">No stored daily bars to chart. Use “Refresh data”.</p>;
  return <div className="rt-chart"><CandleChart bars={state.bars} tickSize={instrument.tick_size ?? null} currency={instrument.currency ?? 'INR'}
    timezone={instrument.timezone ?? 'Asia/Kolkata'} interval="1d" sessionClose={sessionCloseForVenue(instrument.venue)} /></div>;
}

function Sparkline({ points }: { points: SentimentHistoryPoint[] }) {
  if (points.length < 3) return <p className="rt-empty">Not enough analysed history to show a trend.</p>;
  const data = points.slice(-60);
  const w = 600, h = 120;
  const x = (i: number) => (i / (data.length - 1)) * (w - 20) + 10;
  const y = (s: number) => h / 2 - (s * (h / 2 - 10));
  return <svg className="rt-spark" viewBox={`0 0 ${w} ${h}`} role="img" aria-label="Sentiment history, scale −1 to +1" preserveAspectRatio="none">
    <line x1="0" x2={w} y1={h / 2} y2={h / 2} className="rt-axis" />
    <polyline fill="none" strokeWidth="2" className="rt-line" points={data.map((p, i) => `${x(i)},${y(p.score)}`).join(' ')} />
  </svg>;
}

function InstrumentSentiment({ summary, history }: { summary: SentimentAggregate | null; history: SentimentHistoryPoint[] }) {
  if (!summary || summary.status === 'not_analyzed' || summary.status === 'no_news_found' || summary.status === 'successful_empty') {
    return <section className="rt-sec" aria-label="Company news sentiment"><h4>Company news sentiment</h4><p className="rt-empty">{summary?.status === 'no_news_found' ? 'No company news was found in the selected period.' : summary?.status === 'not_analyzed' ? 'Company news is available but has not been analyzed yet.' : 'No analyzed company sentiment is available for this stock.'}</p></section>;
  }
  return <section className="rt-sec" aria-label="Company news sentiment">
    <h4>Company news sentiment · last {summary.coverage.period_days} days</h4>
    {summary.status === 'source_unavailable' && <p className="rt-note">News sources are unavailable; no sentiment score is reported.</p>}
    {summary.status === 'stale' || summary.freshness.is_stale ? <p className="rt-note">Analyzed news is stale; treat this context as uncertain.</p> : null}
    <p><strong>{summary.sentiment?.toUpperCase() ?? 'Unavailable'}</strong>{summary.score !== null ? ` · ${summary.score > 0 ? '+' : ''}${summary.score.toFixed(3)} / 1.000` : ''} · {summary.event_count} events from {summary.article_count} articles · confidence {summary.confidence_score ?? '—'}/100</p>
    {summary.freshness.latest_published_at && <small className="rt-note">Latest analyzed news {ist(summary.freshness.latest_published_at)}</small>}
    {summary.contradictory_evidence && <p className="rt-conflict">Sources disagree on one or more events.</p>}
    <Sparkline points={history} />
  </section>;
}

function EventRow({ event }: { event: SentimentEvent }) {
  const lead = event.items[0];
  const publishers = [...new Set(event.items.map((i) => i.publisher ?? i.source))];
  return <article className="rt-event">
    <header>
      <strong>{lead?.headline ?? 'Event'}</strong>
      <span className={`rt-pill rt-s-${event.sentiment}`}>{event.sentiment}</span>
    </header>
    <p className="rt-event-meta">{words(event.event_category)} · impact {event.impact} · event confidence {event.confidence_score}/100 · {publishers.length} publisher{publishers.length === 1 ? '' : 's'}, {event.items.length} article{event.items.length === 1 ? '' : 's'} grouped as one event{lead ? ` · ${ist(lead.published_at)}` : ''}</p>
    {event.contradictory_sources && <p className="rt-conflict">Publishers disagree on this event.</p>}
    <details><summary>Individual publisher readings</summary>
      <ul>{event.items.map((i) => <li key={i.news_item_id}><span className={`rt-pill rt-s-${i.sentiment}`}>{i.sentiment}</span> {i.publisher ?? i.source} — {i.headline}
        {i.url && <> · <a href={i.url} target="_blank" rel="noreferrer">source</a></>}
        {i.summary && <small>{plainText(i.summary)} (feed summary; full article {i.full_text_status === 'available' ? 'stored' : 'not stored'})</small>}</li>)}</ul>
    </details>
  </article>;
}


const AI_REC: Record<string, string> = { ...REC_TEXT, SELL: 'Sell-leaning' };

const AI_LIST_LIMIT = 3;
function AiList({ title, items, limit = AI_LIST_LIMIT }: { title: string; items: string[]; limit?: number }) {
  const [all, setAll] = useState(false);
  if (!items.length) return null;
  const shown = all ? items : items.slice(0, limit);
  return <div className="rt-ai-list"><h5>{title}</h5><ul>{shown.map((item) => <li key={item}>{item}</li>)}</ul>
    {items.length > limit && <button type="button" className="rt-toggle" aria-expanded={all} onClick={() => setAll((v) => !v)}>{all ? 'Show less' : `Show ${items.length - limit} more`}</button>}</div>;
}

const CLAMP_CHARS = 260;
function AiText({ text }: { text: string }) {
  const [open, setOpen] = useState(false);
  const long = text.length > CLAMP_CHARS;
  return <div><p className={`rt-note${long && !open ? ' rt-clamp' : ''}`}>{text}</p>
    {long && <button type="button" className="rt-toggle" aria-expanded={open} onClick={() => setOpen((v) => !v)}>{open ? 'Show less' : 'Show more'}</button>}</div>;
}

const AI_VALUATION_LABEL: Record<string, string> = { expensive: 'Expensive', fairly_valued: 'Fairly valued', potentially_undervalued: 'Potentially undervalued', insufficient_evidence: 'Insufficient evidence' };

function AiValuationBlock({ view }: { view: AiValuationView }) {
  return <div className="rt-ai-list rt-ai-valuation">
    <h5>Valuation view: {AI_VALUATION_LABEL[view.label] ?? view.label}</h5>
    <p>{view.summary}{view.effect_on_assessment ? ` ${view.effect_on_assessment}` : ''}</p>
    <AiList title="Supporting metrics" items={view.supporting_metrics} limit={2} />
    <AiList title="Provider vs calculated" items={view.provider_vs_calculated} limit={2} />
    <AiList title="Limitations" items={view.limitations} limit={2} />
  </div>;
}

export function AiAnalysisPanel({ brief, horizon }: { brief: Brief; horizon: HorizonKey }) {
  const [status, setStatus] = useState<AiStatus | null>(null);
  const [loadError, setLoadError] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [fresh, setFresh] = useState<Partial<Record<HorizonKey, AiAnalysis>>>({});
  useEffect(() => {
    let active = true;
    setStatus(null);
    setLoadError('');
    setFresh({});
    apiRequest<AiStatus>(`/research/instruments/${brief.instrument_id}/ai-analysis`)
      .then((value) => { if (active) setStatus(value); })
      .catch((reason: Error) => { if (active) setLoadError(reason.message); });
    return () => { active = false; };
  }, [brief.instrument_id, brief.run_id]);
  const analysis = fresh[horizon] ?? status?.analyses[horizon];
  const algorithmic = brief.sections.assessment?.horizons?.[horizon];
  async function run() {
    setBusy(true);
    setError('');
    try {
      const result = await apiRequest<AiAnalysis>(`/research/instruments/${brief.instrument_id}/ai-analysis`, {
        method: 'POST', body: JSON.stringify({ horizon }),
      });
      setFresh((current) => ({ ...current, [horizon]: result }));
    } catch (reason) {
      setError(reason instanceof ApiRequestError || reason instanceof Error ? reason.message : 'AI analysis failed.');
    } finally {
      setBusy(false);
    }
  }
  const unavailable = status && (!status.enabled || !status.configured)
    ? (!status.enabled ? 'AI analysis is disabled on this server (AI_ENABLED).' : 'No Gemini API key (GEMINI_API_KEY) or valid GEMINI_MODEL is configured on the server.')
    : '';
  const cmp = analysis?.comparison;
  return <section className="rt-card rt-ai" aria-label="AI analyst">
    <header className="rt-ai-head">
      <div><h3>AI analyst · {HORIZON_LABEL[horizon]}</h3>
        <p className="rt-note">Optional and independent of the algorithmic score. Reads this stored snapshot only, may disagree with the algorithm, and never changes its score.</p></div>
      <button className="rt-btn rt-primary" type="button" onClick={() => void run()} disabled={busy || !!unavailable || !status || !!analysis}
        title={analysis ? 'An analysis already exists for this snapshot, model and horizon.' : undefined}>
        {busy ? 'Analysing…' : analysis ? 'Analysis stored' : 'Run AI Analysis'}
      </button>
    </header>
    {loadError && <p className="rt-alert rt-alert-error" role="alert">Could not load AI status: {loadError}</p>}
    {unavailable && <p className="rt-note" role="status">{unavailable} The algorithmic assessment above is unaffected.</p>}
    {error && <p className="rt-alert rt-alert-error" role="alert">{error}</p>}
    {busy && <p className="rt-note" aria-live="polite">Sending the stored snapshot to the AI provider…</p>}
    {!analysis && !busy && !unavailable && status && <p className="rt-note">No AI analysis yet for {HORIZON_LABEL[horizon]} on this snapshot. Running it makes one Gemini ({status.model}) API call; results are cached.</p>}
    {analysis && <div className="rt-ai-body">
      <div className="rt-ai-scores">
        <div className="rt-ai-score"><small>AI score</small>
          <strong className={`rt-score rt-${tone(analysis.result.score)}`}>{analysis.result.score === null ? '—' : num(analysis.result.score, 0)}</strong>
          <span className={`rt-rec-chip rec-${analysis.result.recommendation}`}>{AI_REC[analysis.result.recommendation] ?? analysis.result.recommendation}</span>
          <small>AI confidence {analysis.result.confidence}%</small></div>
        <div className="rt-ai-score"><small>Algorithmic score</small>
          <strong className={`rt-score rt-${tone(algorithmic?.score ?? null)}`}>{algorithmic?.score == null ? '—' : num(algorithmic.score, 1)}</strong>
          <span className={`rt-rec-chip rec-${algorithmic?.recommendation ?? 'INSUFFICIENT_EVIDENCE'}`}>{algorithmic ? REC_TEXT[algorithmic.recommendation] : 'Not available'}</span>
          <small>Unchanged by the AI</small></div>
      </div>
      {cmp && <div className={`rt-reasons rt-reasons-${cmp.level === 'material' ? 'warn' : 'info'}`} role="note">
        <strong>{cmp.level === 'not_comparable' ? 'Not comparable' : cmp.level === 'aligned' ? 'Broadly aligned' : cmp.level === 'moderate' ? 'Moderate disagreement' : 'Material disagreement'}</strong>
        <ul>
          {cmp.score_gap !== null && <li>AI score is {Math.abs(cmp.score_gap)} points {cmp.score_gap >= 0 ? 'above' : 'below'} the algorithmic score{cmp.recommendation_differs ? '; the recommendations also differ' : ''}.</li>}
          {cmp.note && <li>{cmp.note}</li>}
          {analysis.result.disagreement_explanation && <li>{analysis.result.disagreement_explanation}</li>}
        </ul></div>}
      <div><p className="rt-ai-summary"><strong>{analysis.result.summary}</strong></p><AiText text={analysis.result.reasoning} /></div>
      {(analysis.result.data_gaps.length > 0 || analysis.result.guardrails_applied.length > 0) && <div className="rt-ai-notes">
        <Reasons title="Missing, stale or thin data the AI acknowledged" items={analysis.result.data_gaps} kind="info" />
        <Reasons title="Guardrails applied" items={analysis.result.guardrails_applied} kind="warn" />
      </div>}
      <div className="rt-ai-grid">
        <AiList title="Strengths" items={analysis.result.strengths} />
        <AiList title="Weaknesses" items={analysis.result.weaknesses} />
        <AiList title="Risks" items={analysis.result.risks} />
      </div>
      <div className="rt-ai-grid">
        {([['Bull case', analysis.result.bull_case], ['Bear case', analysis.result.bear_case]] as const).map(([label, scenario]) => <div className="rt-ai-list" key={label}>
          <h5>{label}</h5><p>{scenario.thesis}</p>
          <AiList title="Drivers" items={scenario.drivers} limit={2} /><AiList title="Would be invalidated by" items={scenario.invalidated_by} limit={2} />
        </div>)}
        {analysis.result.valuation_view && <AiValuationBlock view={analysis.result.valuation_view} />}
      </div>
      <p className="rt-ai-foot">{analysis.source === 'local_gate' ? 'No AI call was made: the snapshot had no usable evidence. ' : ''}
        Gemini {analysis.model} · {analysis.prompt_version} · {ist(analysis.created_at)} · {HORIZON_LABEL[analysis.horizon]} · snapshot {analysis.snapshot_hash.slice(0, 10)}
        {analysis.cached ? ' · stored result (no new API call)' : ''} · {analysis.disclaimer}</p>
    </div>}
  </section>;
}

const PRIMARY_KEYS = ['market_cap', 'enterprise_value', 'pe_ttm', 'pb', 'ev_ebitda', 'price_to_sales', 'peg', 'dividend_yield'];
const QUALITY_KEYS = ['roe', 'roce', 'interest_coverage', 'book_value_per_share'];
const PROVIDER_NAME: Record<string, string> = { dhan: 'Dhan', yfinance: 'Yahoo', screener: 'Screener', angel_one: 'Angel One', twelve_data: 'Twelve Data' };

const fixed2 = (value: string) => Number(value).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const hasValue = (m: ValuationMetric | undefined): m is ValuationMetric => !!m && m.value !== null;
const sourceLabel = (m: ValuationMetric) => m.origin === 'provider_reported' ? (PROVIDER_NAME[m.provider ?? ''] ?? m.provider ?? 'Provider') : m.origin === 'calculated' ? 'Calculated' : null;

function valuationText(metric: ValuationMetric, currency: string): string {
  if (metric.value === null) return 'Unavailable';
  if (metric.unit === '%') return `${fixed2(metric.value)}%`;
  if (metric.unit === 'x') return `${fixed2(metric.value)}x`;
  if (metric.unit.endsWith('/share')) return formatMoney(metric.value, currency);
  return formatMoney(metric.value, currency);
}

function ValuationCard({ metric, currency, compact = false }: { metric: ValuationMetric; currency: string; compact?: boolean }) {
  const source = sourceLabel(metric);
  const differs = metric.cross_check?.disagrees;
  return <div className={`rt-vcard${compact ? ' rt-vcard-compact' : ''}`}>
    <span className="rt-vlabel">{metric.label}</span>
    <b className="rt-vvalue">{valuationText(metric, currency)}</b>
    <span className="rt-vsource">{source}{differs ? <span className="rt-vflag" title={`The ${metric.cross_check?.origin} figure is ${metric.cross_check?.value}`}> · differs from calculated</span> : null}</span>
  </div>;
}

function ValuationPanel({ valuation }: { valuation: Valuation | undefined }) {
  if (!valuation || valuation.error) {
    return <p className="rt-empty">{valuation?.error ?? 'This report was generated before Valuation Intelligence existed. Run research again.'}</p>;
  }
  const primary = PRIMARY_KEYS.map((k) => valuation.metrics[k]).filter(hasValue);
  const quality = QUALITY_KEYS.map((k) => valuation.metrics[k]).filter(hasValue);
  return <>
    <header className="rt-vhead">
      <h3>Valuation</h3>
      {valuation.price.current && <span className="rt-vprice">{formatMoney(valuation.price.value, valuation.currency)} <small>close {valuation.price.as_of}</small></span>}
    </header>
    {primary.length === 0 && quality.length === 0 && <p className="rt-empty">No valuation metrics can be shown yet: {valuation.price.current ? 'the required fundamentals are missing.' : (valuation.price.problem ?? 'there is no current share price.')}</p>}
    {primary.length > 0 && <div className="rt-vgrid">{primary.map((m) => <ValuationCard key={m.key} metric={m} currency={valuation.currency} />)}</div>}
    {quality.length > 0 && <section className="rt-vsection"><h4>Financial quality</h4>
      <div className="rt-vgrid rt-vgrid-compact">{quality.map((m) => <ValuationCard key={m.key} metric={m} currency={valuation.currency} compact />)}</div></section>}


  </>;
}
function signed(value: string | null | undefined) {
  if (value === null || value === undefined) return <span className="rt-muted">—</span>;
  const n = Number(value);
  if (!Number.isFinite(n)) return <span className="rt-muted">—</span>;
  return <span className={n > 0 ? 'rt-up' : n < 0 ? 'rt-down' : 'rt-muted'}>{n > 0 ? '+' : ''}{num(n, 2)}</span>;
}

function ShareholdingTrend({ history }: { history: ShareholdingHistory | undefined }) {
  if (!history) return <p className="rt-empty">Shareholding history is not part of this older report. Run research again.</p>;
  if (history.status !== 'available' || !history.categories?.length) {
    return <p className="rt-empty">{history.error ?? history.message ?? 'No quarterly shareholding history is stored.'}</p>;
  }
  const quarters = history.quarters ?? [];
  const qLabel = (iso: string) => new Date(`${iso}T00:00:00Z`).toLocaleDateString('en-IN', { month: 'short', year: '2-digit', timeZone: 'UTC' });
  return <>
    <h4>Change in holding by quarter</h4>
    <div className="rt-table-wrap"><table className="rt-table rt-compact rt-sh-trend">
      <thead><tr><th>Category</th><th>Latest %</th><th>QoQ (pp)</th><th>YoY (pp)</th>{quarters.map((q) => <th key={q}>{qLabel(q)}</th>)}</tr></thead>
      <tbody>{history.categories.map((c) => {
        const latest = c.points[0];
        return <tr key={c.key}><th scope="row">{c.label}</th><td><b>{latest?.percent == null ? '—' : `${num(latest.percent, 2)}%`}</b></td>
          <td>{signed(latest?.change_qoq)}</td><td>{signed(latest?.change_yoy)}</td>
          {c.points.map((p) => <td key={p.period_end}>{p.percent == null ? '—' : num(p.percent, 2)}</td>)}</tr>;
      })}</tbody>
    </table></div>
    <p className="rt-note">{history.note} Quarters shown: {quarters.length}.</p>
  </>;
}

function Marked({ text, facts, field }: { text: string; facts: NewsHighlight['facts']; field: 'headline' | 'summary' }) {
  const parts: React.ReactNode[] = [];
  let at = 0;
  facts.filter((f) => f.field === field).sort((a, b) => a.start - b.start).forEach((f, i) => {
    if (f.start < at || f.end > text.length) return;
    parts.push(text.slice(at, f.start), <mark key={i} className={`rt-mark rt-mark-${f.kind}`}>{text.slice(f.start, f.end)}</mark>);
    at = f.end;
  });
  parts.push(text.slice(at));
  return <>{parts}</>;
}

function HighlightRow({ item }: { item: NewsHighlight }) {
  return <li className={`rt-hl rt-hl-${item.importance}`}>
    <div className="rt-hl-tags">
      <span className={`rt-pill rt-imp-${item.importance}`}>{item.importance}</span>
      {item.tags.slice(0, 3).map((t) => <span key={t.tag} className="rt-chip">{t.label}</span>)}
    </div>
    <p className="rt-hl-head">{item.url ? <a href={item.url} target="_blank" rel="noreferrer"><Marked text={item.headline} facts={item.facts} field="headline" /></a>
      : <Marked text={item.headline} facts={item.facts} field="headline" />}</p>
    {item.summary && <p className="rt-hl-sum"><Marked text={item.summary} facts={item.facts} field="summary" /></p>}
    <small>{item.publisher ?? 'Publisher not identified'} · {item.published_at ? ist(item.published_at) : 'publication time unavailable'}</small>
  </li>;
}

function NewsHighlightsPanel({ highlights, limit }: { highlights: NewsHighlights | undefined; limit?: number }) {
  if (!highlights) return <p className="rt-empty">Key-news highlights are not part of this older report. Run research again.</p>;
  if (highlights.status !== 'available' || !highlights.items?.length) return <p className="rt-empty">{highlights.error ?? highlights.message ?? 'No highlights.'}</p>;
  return <>
    <ul className={`rt-hl-list${limit === undefined ? ' rt-scroll' : ''}`} {...(limit === undefined ? { tabIndex: 0, 'aria-label': 'Company news, scrollable' } : {})}>{highlights.items.slice(0, limit).map((item) => <HighlightRow key={`${item.headline}-${item.published_at}`} item={item} />)}</ul>
    {limit === undefined && <p className="rt-note">{highlights.note} Showing {highlights.items.length} of {highlights.total_articles} stored articles, most important first.</p>}
  </>;
}

function ShareholdingPanel({ shareholding, history }: { shareholding: Shareholding | undefined; history?: ShareholdingHistory }) {
  if (!shareholding || shareholding.status === 'unavailable') {
    return <>
      <h3>Shareholding</h3>
      <ShareholdingTrend history={history} />
      <p className="rt-empty">{shareholding?.warnings?.[0] ?? 'This report was generated before shareholding data was collected. Run research again.'}</p>
    </>;
  }
  return <>
    <h3>Shareholding</h3>
    <ShareholdingTrend history={history} />
    <details className="rt-fold" open><summary>Latest shareholding % (Dhan, undated snapshot)</summary>
    <div className="rt-reasons rt-reasons-warn" role="note"><strong>Read with care</strong>
      <ul>
        <li>Reporting period: <b>{shareholding.reporting_period_note}</b>. These figures are an undated snapshot and must not be read as the latest quarter&apos;s shareholding pattern.</li>
        {shareholding.warnings.map((warning) => <li key={warning}>{warning}</li>)}
      </ul>
    </div>
    <div className="rt-table-wrap"><table className="rt-table">
      <thead><tr><th>Category</th><th>Holding</th><th>Source</th><th>Retrieved</th><th>Reporting period</th></tr></thead>
      <tbody>{shareholding.holdings.map((h) => <tr key={h.key}>
        <th scope="row">{h.label}</th>
        <td><b>{h.percent === null ? 'Not provided' : `${num(h.percent, 2)}%`}</b></td>
        <td>Dhan</td>
        <td>{ist(shareholding.retrieved_at)}</td>
        <td>Not provided by source</td>
      </tr>)}</tbody>
    </table></div>
    <p className="rt-note">Itemised above: {shareholding.sum_percent === null || shareholding.sum_percent === undefined ? '—' : `${num(shareholding.sum_percent, 2)}%`}. Not itemised by the source: {shareholding.not_itemised_percent === null || shareholding.not_itemised_percent === undefined ? '—' : `${num(shareholding.not_itemised_percent, 2)}%`} (other categories such as government, trusts or depositary receipts are not returned).</p>
    </details>
  </>;
}

type SavedImportResult = {
  basis: string;
  created_periods: string[];
  filled_fields: Record<string, string[]>;
  conflicts: unknown[];
  gaps_before: Record<string, { stored_periods: number }>;
  gaps_after: Record<string, { stored_periods: number }>;
};

function SavedFinancialImport({ instrumentId, onRunResearch }: { instrumentId: string; onRunResearch?: () => void }) {
  const [html, setHtml] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<SavedImportResult | null>(null);
  async function importSavedPage() {
    setBusy(true); setError(''); setResult(null);
    try {
      const response = await apiRequest<SavedImportResult>(`/research/instruments/${instrumentId}/screener-import`, {
        method: 'POST', body: JSON.stringify({ html }),
      });
      setResult(response); setHtml('');
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Saved financial page could not be imported.');
    } finally { setBusy(false); }
  }
  return <details className="rt-fold">
    <summary>Fill missing financial periods from a saved company page</summary>
    <p className="rt-note">Save the company page from your browser and paste its HTML here. Nexus processes that saved page; it does not fetch the site. Existing values are preserved and source conflicts are listed.</p>
    <label className="rt-note" htmlFor="saved-financial-html">Saved page HTML</label>
    <textarea id="saved-financial-html" value={html} onChange={(event) => setHtml(event.target.value)} rows={5} maxLength={3_000_000} className="rt-source-textarea" />
    <button className="rt-btn rt-ghost" type="button" disabled={busy || !html.trim()} onClick={() => void importSavedPage()}>{busy ? 'Importing…' : 'Import saved page'}</button>
    {error && <p className="rt-alert" role="alert">{error}</p>}
    {result && <div role="status" className="rt-note">
      <p>Import complete ({result.basis}). Added {result.created_periods.length} period(s); found {result.conflicts.length} source conflict(s).</p>
      <p>Annual periods: {result.gaps_before.annual?.stored_periods ?? '—'} → {result.gaps_after.annual?.stored_periods ?? '—'}. Quarterly periods: {result.gaps_before.quarterly?.stored_periods ?? '—'} → {result.gaps_after.quarterly?.stored_periods ?? '—'}.</p>
      {result.conflicts.length > 0 && <p>Conflicting values were not averaged. Review their source details in the research evidence.</p>}
      {onRunResearch && <button className="rt-btn rt-ghost" type="button" onClick={onRunResearch}>Refresh research report</button>}
    </div>}
  </details>;
}

export function ResearchBriefView({ brief, instrument, sentimentSummary = null, sentimentHistory = [], onRunResearch }: {
  brief: Brief; instrument?: Instrument | null; horizon?: HorizonKey; onHorizon?: (h: HorizonKey) => void; sentimentSummary?: SentimentAggregate | null; sentimentHistory?: SentimentHistoryPoint[]; showAi?: boolean;
  engineShown?: boolean; onRunResearch?: () => void;   // the engine's call is on screen above: show this report's score as evidence only, with no second Buy/Watch
}) {
  const [tab, setTab] = useState<Tab>('Summary');
  const { fundamentals, technicals, news, news_sentiment: sentiment, collector_status: collectors, data_quality: quality } = brief.sections;
  const companyEvents = useMemo(() => (sentiment?.events ?? []).filter((e) => e.items.some((i) => i.instrument_id === brief.instrument_id)), [sentiment, brief.instrument_id]);
  const marketEvents = (sentiment?.events.length ?? 0) - companyEvents.length;
  const groupedQuality = useMemo(() => {
    const groups = new Map<string, QualityItem & { count: number }>();
    quality.items.filter((item) => item.kind !== 'not_applicable').forEach((item) => {
      const key = `${item.kind}|${item.reason}`;
      groups.set(key, { ...item, count: (groups.get(key)?.count ?? 0) + 1 });
    });
    return [...groups.values()];
  }, [quality.items]);
  const expectedBlanks = quality.items.filter((item) => item.kind === 'not_applicable').length;
  const onTabKey = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    if (event.key !== 'ArrowRight' && event.key !== 'ArrowLeft') return;
    event.preventDefault();
    const next = TABS[(index + (event.key === 'ArrowRight' ? 1 : TABS.length - 1)) % TABS.length];
    setTab(next);
    document.getElementById(`rt-tab-${next}`)?.focus();
  };
  const snap = fundamentals.snapshot.values ?? {};

  return <div className="rt-report" id="research-report">
    <div className="rt-tabs" role="tablist" aria-label="Research sections">
      {TABS.map((name, index) => <button key={name} id={`rt-tab-${name}`} role="tab" type="button" aria-selected={tab === name} aria-controls="rt-panel"
        tabIndex={tab === name ? 0 : -1} className={tab === name ? 'active' : ''} onClick={() => setTab(name)} onKeyDown={(e) => onTabKey(e, index)}>{name}</button>)}
    </div>
    <section className="rt-card rt-panel" id="rt-panel" role="tabpanel" aria-labelledby={`rt-tab-${tab}`}>
      {tab === 'Summary' && <>
        <h4>Key news</h4>
        <NewsHighlightsPanel highlights={brief.sections.news_highlights} limit={3} />
        <details className="rt-fold"><summary>Company snapshot</summary>
        {fundamentals.snapshot.status === 'available' ? <dl className="rt-kv">{Object.entries(snap).map(([name, item]) => <div key={name}><dt>{words(name)}</dt><dd>{item.value === null ? '—' : name === 'market_cap' ? formatMoney(item.value, instrument?.currency) : Number.isFinite(Number(item.value)) && name !== 'sector' && name !== 'industry' ? num(item.value, 2) : item.value}</dd></div>)}</dl>
          : <p className="rt-empty">No company snapshot is stored.</p>}
        </details>
        {fundamentals.snapshot.conflicts && fundamentals.snapshot.conflicts.length > 0 && <Reasons title="Providers disagree (values kept separate, never averaged)" kind="warn"
          items={fundamentals.snapshot.conflicts.map((c) => `${words(c.field)}: ${c.source_a} ${c.value_a} vs ${c.source_b} ${c.value_b}`)} />}
      </>}
      {tab === 'Fundamentals' && <>
        <nav className="rt-subnav" aria-label="Fundamentals sections">
          {[['factors', 'Quality'], ['valuation', 'Valuation'], ['shareholding', 'Shareholding'], ['statements', 'Statements']].map(([id, label]) => <button key={id} type="button" className="rt-link" onClick={() => document.getElementById(`rt-sec-${id}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' })}>{label}</button>)}
        </nav>
        <section className="rt-sec" id="rt-sec-factors"><h3>Company fundamentals</h3><p className="rt-note">Financial data and its source periods are available in the Statements and Valuation sections.</p>
          <h4>Cash-flow quality review</h4>
          {brief.sections.financial_forensics?.status === 'available' ? <>
            {brief.sections.financial_forensics.cash_conversion && <p className="rt-note">Cumulative operating cash flow / cumulative net income: <b>{num(brief.sections.financial_forensics.cash_conversion.value, 2)}×</b> across {brief.sections.financial_forensics.cash_conversion.periods.join(', ')}. The review threshold is provisional.</p>}
            {brief.sections.financial_forensics.findings.length ? <ul className="rt-list">{brief.sections.financial_forensics.findings.map((finding, index) => <li key={`${finding.code}-${finding.period_end}-${index}`}><span className="rt-pill rt-q-conflicting">Review</span> {finding.message} <small>{finding.period_end}</small></li>)}</ul> : <p className="rt-note">No cash-flow review indicator was triggered in the available periods.</p>}
            {brief.sections.financial_forensics.limitations?.map((item) => <small className="rt-note" key={item}>{item}</small>)}
          </> : <p className="rt-note">{brief.sections.financial_forensics?.reason ?? 'Cash-flow quality review is unavailable in this report.'}</p>}
          <small className="rt-note">These checks identify questions for review; they do not establish fraud or misconduct.</small>
        </section>
        <section className="rt-sec" id="rt-sec-valuation"><ValuationPanel valuation={brief.sections.valuation} /></section>
        <section className="rt-sec" id="rt-sec-shareholding"><ShareholdingPanel shareholding={brief.sections.shareholding} history={brief.sections.shareholding_history} /></section>
        <section className="rt-sec" id="rt-sec-statements">
        <h3>Financial statements</h3>
        <StatementsTable brief={brief} />
        {instrument && !instrument.is_synthetic && <SavedFinancialImport instrumentId={instrument.id} onRunResearch={onRunResearch} />}

        </section>
      </>}
      {tab === 'Technicals' && <>
        <h3>Technical analysis · stored daily bars</h3>
        {technicals.staleness?.reason && <div className="rt-reasons rt-reasons-block"><strong>Technical data is not current</strong><ul><li>{technicals.staleness.reason}</li></ul></div>}
        {technicals.message && !technicals.staleness?.reason && <p className="rt-note">{technicals.message}</p>}
        {instrument && !instrument.is_synthetic ? <TechnicalChart instrument={instrument} refreshKey={brief.run_id} /> : <p className="rt-empty">No chart for synthetic or unselected instruments.</p>}
        <small className="rt-note">Source {technicals.source ?? '—'} · latest bar {technicals.latest_bar ? technicals.latest_bar.slice(0, 10) : '—'}{technicals.staleness?.expected_session ? ` · expected session ${technicals.staleness.expected_session}` : ''}</small>
      </>}
      {tab === 'News' && <>
        <h3>Company news</h3>
        <InstrumentSentiment summary={sentimentSummary ?? sentiment ?? null} history={sentimentHistory} />
        <NewsHighlightsPanel highlights={brief.sections.news_highlights} />
        <details className="rt-fold"><summary>All stored events and feed headlines</summary>
        <p className="rt-note">Stored headlines and permitted summaries only; full article text is not assumed. Duplicate articles on one event are grouped. Market-wide news is under the collapsed “Market-wide news” panel above.</p>
        {companyEvents.length === 0 ? <p className="rt-empty">No analysed company-mapped news events in the period. Missing news is not treated as neutral.</p> : companyEvents.map((e) => <EventRow key={e.event_key} event={e} />)}
        {marketEvents > 0 && <p className="rt-note">{marketEvents} market/sector/macro event group(s) were also in the sentiment window and are excluded from company evidence.</p>}
        {news.items.length > 0 && <><h4>Headlines from configured company feeds</h4><ul className="rt-list">{news.items.map((item, index) => <li key={`${item.source_id}-${index}`}>
          <a href={item.url} target="_blank" rel="noreferrer">{item.headline}</a><small>{item.publisher} · {item.published_at ? ist(item.published_at) : 'publication time unavailable'}</small></li>)}</ul></>}
        {news.items.length === 0 && news.message && <p className="rt-note">{news.message}</p>}
        </details>
      </>}
      {tab === 'Evidence' && <>
        <h3>Data quality &amp; sources</h3>
        {expectedBlanks > 0 && <p className="rt-note">{expectedBlanks} blank field{expectedBlanks === 1 ? ' is' : 's are'} expected (not filed for that period, or not used for this kind of company) and not counted as gaps.</p>}
        {groupedQuality.length === 0 ? <p className="rt-empty">No stale, unavailable, failed-fetch or synthetic items recorded.</p> : <ul className="rt-list">{groupedQuality.map((item) => <li key={`${item.kind}-${item.reason}`}>
          <span className={`rt-pill rt-q-${item.kind}`}>{words(item.kind)}</span> {item.reason}{item.count > 1 && <small> · repeated across {item.count} fields</small>}</li>)}</ul>}
        {brief.failures.length > 0 && <Reasons title="Sources that failed" kind="block" items={brief.failures.map((f) => `${f.source} (${f.stage}): ${f.reason}`)} />}
        {collectors && <details className="rt-more"><summary>Collector status</summary><ul className="rt-list">{Object.entries(collectors).map(([name, item]) => <li key={name}><b>{words(name)}</b>: {item.state}{item.detail ? ` — ${item.detail}` : ''}</li>)}</ul></details>}
        <p className="rt-note">Run {brief.status} · started {ist(brief.started_at)}{brief.finished_at ? ` · finished ${ist(brief.finished_at)}` : ''} · {brief.sources_succeeded}/{brief.sources_attempted} permitted sources succeeded.</p>
      </>}
    </section>
    <p className="rt-disclaimer">{/not investment advice/i.test(brief.sections.disclaimer ?? '') ? brief.sections.disclaimer : `${brief.sections.disclaimer ?? ''} Decision support, not investment advice.`.trim()}</p>
  </div>;
}

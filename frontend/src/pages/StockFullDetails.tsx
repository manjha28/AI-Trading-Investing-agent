import { useEffect, useMemo, useState, type ReactNode } from 'react';
import { apiRequest } from '../api';
import { formatMoney } from '../lib/formatMoney';
import { inr, when, type Row } from './DailyReport';
import type { Brief, HorizonKey, ValuationMetric } from './researchTypes';
import './research.css';

/** Market watch's one-page read of a stock: the current call, usable levels, reported financials, ownership and news.
 *  Internal model scores and technical calculations stay out of this summary. Missing data shows "—", never 0. */

const HZ: Record<HorizonKey, string> = { swing: 'Swing', positional: 'Positional', long_term: 'Long-term' };
const HZ_SPAN: Record<HorizonKey, string> = { swing: 'days to weeks', positional: 'weeks to months', long_term: 'months to years' };
const ORDER: HorizonKey[] = ['swing', 'positional', 'long_term'];

const n = (v: string | number | null | undefined): number | null => { if (v === null || v === undefined || v === '') return null; const x = Number(v); return Number.isFinite(x) ? x : null; };
const fmt = (v: string | number | null | undefined, digits = 1): string => { const x = n(v); return x === null ? '—' : x.toLocaleString('en-IN', { maximumFractionDigits: digits, minimumFractionDigits: digits }); };
const signed = (v: number | null, digits = 1, unit = '%'): string => (v === null ? '—' : `${v > 0 ? '+' : ''}${v.toLocaleString('en-IN', { maximumFractionDigits: digits, minimumFractionDigits: digits })}${unit}`);
const toneOf = (v: number | null): string => (v === null ? '' : v > 0 ? 'fd-up' : v < 0 ? 'fd-down' : '');

function metricText(m: ValuationMetric | undefined): string {
  if (!m || m.value === null || (m.status !== 'calculated' && m.status !== 'reported')) return '—';
  if (m.unit === '%') return `${fmt(m.value, 1)}%`;
  if (m.unit === 'x') return `${fmt(m.value, 1)}×`;
  if (/^[A-Z]{3}$/.test(m.unit)) return formatMoney(m.value, m.unit);
  return `${fmt(m.value, 2)} ${m.unit}`;
}

function Stat({ label, value, note, tone }: { label: string; value: ReactNode; note?: ReactNode; tone?: string }) {
  return <div className="fd-stat"><dt>{label}</dt><dd className={tone}>{value}</dd>{note && <small>{note}</small>}</div>;
}

function Card({ title, children }: { title: string; children: ReactNode }) {
  return <section className="rt-card fd-card" aria-label={title}><h4>{title}</h4>{children}</section>;
}

/** The engine's call on each horizon, with its levels in one line, and the reasons for the one selected. */
function CallStrip({ row, horizon, onHorizon }: { row: Row; horizon: HorizonKey; onHorizon: (h: HorizonKey) => void }) {
  const eng = row.engine?.horizons?.[horizon];
  return <section className="rt-card fd-call" aria-label="The call">
    <div className="fd-call-head"><h4>The call</h4>{row.held && <span className="fd-chip">You hold {row.quantity ? `${row.quantity} shares` : 'this stock'}</span>}{row.stale && <span className="fd-chip fd-chip-warn">Research not current</span>}</div>
    <div className="fd-hz" role="tablist" aria-label="Horizon">
      {ORDER.map((h) => {
        const e = row.engine?.horizons?.[h]; const lv = row.levels?.[h];
        const t1 = lv?.targets?.[0]?.price;
        return <button key={h} type="button" role="tab" aria-selected={horizon === h} className={`fd-hz-tile${horizon === h ? ' active' : ''}`} onClick={() => onHorizon(h)}>
          <small>{HZ[h]} · {HZ_SPAN[h]}</small>
          <b>{e?.label ?? '—'}</b>
          <span className="fd-levels">{lv?.status === 'available' ? `Entry ${inr(lv.entry_zone?.low)}–${inr(lv.entry_zone?.high)} · Stop ${inr(lv.stop)}${t1 ? ` · Target ${inr(t1)}` : ''}` : 'No levels for this horizon'}</span>
        </button>;
      })}
    </div>
    {eng?.why && eng.why.length > 0 && <ul className="fd-why" aria-label={`Why ${HZ[horizon]}`}>{eng.why.slice(0, 4).map((w) => <li key={w}>{w}</li>)}</ul>}
  </section>;
}

/** One bar per research dimension, coloured by its score, with the dimension's own one-line reading. */
function Valuation({ brief }: { brief: Brief }) {
  const v = brief.sections.valuation; const m = v && !v.error ? v.metrics : {};
  const peer = (key: string) => { const p = v?.peer_comparison?.metrics?.[key]; return p?.peer_median ? `Peers ${fmt(p.peer_median, 1)}×` : undefined; };
  const label = v?.scoring?.status === 'scored' ? v.scoring.label : null;
  return <Card title="Valuation">
    {label && <p className="fd-lead">{label}</p>}
    <dl className="fd-stats">
      <Stat label="Market cap" value={metricText(m.market_cap)} />
      <Stat label="P/E" value={metricText(m.pe_ttm)} note={peer('pe_ttm')} />
      <Stat label="P/B" value={metricText(m.pb)} note={peer('pb')} />
      <Stat label="EV/EBITDA" value={metricText(m.ev_ebitda)} />
      <Stat label="Dividend yield" value={metricText(m.dividend_yield)} />
      <Stat label="PEG" value={metricText(m.peg)} />
    </dl>
  </Card>;
}

function Quality({ brief }: { brief: Brief }) {
  const v = brief.sections.valuation; const m = v && !v.error ? v.metrics : {};
  const annual = brief.sections.fundamentals.periods.filter((p) => p.period_type === 'annual').sort((a, b) => b.period_end.localeCompare(a.period_end))[0];
  const margin = n(annual?.values.operating_margin?.value);
  return <Card title="Business quality">
    <dl className="fd-stats">
      <Stat label="Return on equity" value={metricText(m.roe)} />
      <Stat label="Return on capital" value={metricText(m.roce)} />
      <Stat label="Operating margin" value={margin === null ? '—' : `${fmt(margin, 1)}%`} note={annual ? `Year to ${annual.period_end.slice(0, 7)}` : undefined} />
      <Stat label="Interest cover" value={metricText(m.interest_coverage)} />
      <Stat label="Net debt / EBITDA" value={metricText(m.net_debt_ebitda)} />
    </dl>
    {brief.sections.assessment?.financial_sector && <small>Bank or finance company: leverage and margin ratios are not comparable here.</small>}
  </Card>;
}

/** Revenue and profit for the last five years as paired bars, with the latest year's and quarter's growth. */
function Growth({ brief }: { brief: Brief }) {
  const years = brief.sections.fundamentals.periods.filter((p) => p.period_type === 'annual').sort((a, b) => a.period_end.localeCompare(b.period_end)).slice(-5);
  const trend = brief.sections.financials_trend.periods;
  const latest = (kind: string) => trend.filter((p) => p.period_type === kind).sort((a, b) => b.period_end.localeCompare(a.period_end))[0];
  const ya = latest('annual'); const qa = latest('quarterly');
  const yoy = (p: typeof ya, key: string) => n(p?.values[key]?.year_on_year_growth_pct);
  const top = Math.max(1, ...years.flatMap((p) => [Math.abs(n(p.values.revenue?.value) ?? 0), Math.abs(n(p.values.net_income?.value) ?? 0)]));
  const cur = years[0]?.currency;
  const h = (v: number | null) => `${v === null ? 0 : (Math.abs(v) / top) * 100}%`;
  return <Card title="Growth">
    <dl className="fd-stats">
      <Stat label="Revenue, last year" value={signed(yoy(ya, 'revenue'))} tone={toneOf(yoy(ya, 'revenue'))} note={ya ? `Year to ${ya.period_end.slice(0, 7)}` : undefined} />
      <Stat label="Profit, last year" value={signed(yoy(ya, 'net_income'))} tone={toneOf(yoy(ya, 'net_income'))} />
      <Stat label="Revenue, last quarter" value={signed(yoy(qa, 'revenue'))} tone={toneOf(yoy(qa, 'revenue'))} note={qa ? `vs a year before, ${qa.period_end.slice(0, 7)}` : undefined} />
      <Stat label="Profit, last quarter" value={signed(yoy(qa, 'net_income'))} tone={toneOf(yoy(qa, 'net_income'))} />
    </dl>
    {years.length > 1 ? <div className="fd-bars" role="img" aria-label={`Revenue and profit by year: ${years.map((p) => `${p.period_end.slice(0, 4)} ${formatMoney(p.values.revenue?.value ?? null, cur)} and ${formatMoney(p.values.net_income?.value ?? null, cur)}`).join('; ')}`}>
      {years.map((p) => { const r = n(p.values.revenue?.value); const ni = n(p.values.net_income?.value); return <div key={p.period_end} className="fd-bar-pair">
        <div className="fd-bar-cols"><i className="fd-rev" style={{ height: h(r) }} title={`Revenue ${formatMoney(r, cur)}`} /><i className={ni !== null && ni < 0 ? 'fd-loss' : 'fd-profit'} style={{ height: h(ni) }} title={`Profit ${formatMoney(ni, cur)}`} /></div>
        <small>{p.period_end.slice(0, 4)}</small></div>; })}
    </div> : <small>Fewer than two years of statements are stored.</small>}
    {years.length > 1 && <p className="fd-legend"><span className="fd-key fd-rev" />Revenue <span className="fd-key fd-profit" />Profit <span className="fd-key fd-loss" />Loss</p>}
  </Card>;
}

function Ownership({ brief }: { brief: Brief }) {
  const hist = brief.sections.shareholding_history; const snap = brief.sections.shareholding;
  const rows = (hist?.status === 'available' ? hist.categories ?? [] : []).map((c) => {
    const p = [...c.points].sort((a, b) => b.period_end.localeCompare(a.period_end))[0];
    return { key: c.key, label: c.label, pct: n(p?.percent), qoq: n(p?.change_qoq), period: p?.period_end as string | undefined };
  }).filter((r) => r.pct !== null);
  const fallback = rows.length === 0 && snap?.status === 'available' ? snap.holdings.filter((h) => h.percent !== null).map((h) => ({ key: h.key, label: h.label, pct: n(h.percent), qoq: null as number | null, period: undefined as string | undefined })) : [];
  const shown = rows.length ? rows : fallback;
  return <Card title="Who owns it">
    {shown.length === 0 ? <small>No shareholding is stored for this stock.</small> : <ul className="fd-own">{shown.slice(0, 5).map((r) => <li key={r.key}>
      <span>{r.label}</span><span className="fd-own-bar"><i style={{ width: `${Math.min(100, r.pct ?? 0)}%` }} /></span><b>{fmt(r.pct, 1)}%</b>
      <small className={toneOf(r.qoq)}>{r.qoq === null ? '' : `${signed(r.qoq, 2, ' pts')} in the quarter`}</small></li>)}</ul>}
    {shown[0]?.period ? <small>Quarter ending {shown[0].period.slice(0, 7)}.</small> : shown.length > 0 && <small>Undated snapshot from the data provider.</small>}
  </Card>;
}

function News({ brief }: { brief: Brief }) {
  const items = (brief.sections.news_highlights?.items ?? []).slice().sort((a, b) => b.importance_score - a.importance_score).slice(0, 3);
  const s = brief.sections.news_sentiment;
  const mood = s && s.status === 'available' && s.sentiment ? `${s.sentiment[0].toUpperCase()}${s.sentiment.slice(1)} tone across ${s.article_count} article${s.article_count === 1 ? '' : 's'}` : null;
  return <Card title="In the news">
    {mood && <p className={`fd-lead ${s?.sentiment === 'positive' ? 'fd-up' : s?.sentiment === 'negative' ? 'fd-down' : ''}`}>{mood}</p>}
    {items.length === 0 ? <small>No company news is stored for the last few weeks.</small> : <ul className="fd-news">{items.map((i) => <li key={`${i.headline}-${i.published_at}`}>
      <span className={`fd-dot fd-${i.importance === 'high' ? 'bad' : i.importance === 'medium' ? 'mid' : 'mute'}`} title={`${i.importance} importance`} />
      <div>{i.url ? <a href={i.url} target="_blank" rel="noreferrer">{i.headline}</a> : i.headline}<small>{[i.publisher, i.published_at ? when(i.published_at) : null].filter(Boolean).join(' · ')}</small></div></li>)}</ul>}
  </Card>;
}

export function StockFullDetails({ instrumentId, symbol, onOpenResearch }: { instrumentId: string; symbol: string; name?: string; onOpenResearch?: (id: string) => void }) {
  const [row, setRow] = useState<Row | null>(null);
  const [brief, setBrief] = useState<Brief | null>(null);
  const [state, setState] = useState<'loading' | 'ready' | 'none'>('loading');
  const [horizon, setHorizon] = useState<HorizonKey>('positional');
  useEffect(() => {
    let active = true;
    setRow(null); setBrief(null); setState('loading');
    void Promise.allSettled([apiRequest<Row>(`/research/daily-report/${instrumentId}`), apiRequest<Brief>(`/research/instruments/${instrumentId}/brief`)]).then(([r, b]) => {
      if (!active) return;
      const gotRow = r.status === 'fulfilled' && r.value ? r.value : null;
      const gotBrief = b.status === 'fulfilled' && b.value?.sections ? b.value : null;
      setRow(gotRow); setBrief(gotBrief);
      const head = gotRow?.engine?.headline?.horizon;
      if (head) setHorizon(head as HorizonKey);
      setState(gotRow || gotBrief ? 'ready' : 'none');
    });
    return () => { active = false; };
  }, [instrumentId]);
  const gaps = useMemo(() => [...new Set((brief?.sections.data_quality?.items ?? []).filter((i) => i.kind !== 'not_applicable').map((i) => i.reason))], [brief]);
  return <div className="rt-root watch-details fd-root" aria-label={`${symbol} full details`}>
    {state === 'loading' && <div className="table-empty" aria-busy="true">Loading the research for {symbol}…</div>}
    {state === 'none' && <div className="table-empty">No research for {symbol} yet. It is researched automatically once it is in your universe.</div>}
    {row?.engine ? <CallStrip row={row} horizon={horizon} onHorizon={setHorizon} /> : row && <section className="rt-card fd-call" aria-label="The call"><h4>The call</h4><p className="fd-lead">{row.action}</p></section>}
    {brief && <>
      <div className="fd-grid">
        <Valuation brief={brief} />
        <Quality brief={brief} />
        <Growth brief={brief} />
        <Ownership brief={brief} />
        <News brief={brief} />
      </div>
      {gaps.length > 0 && <details className="rt-fold fd-gaps"><summary>{gaps.length} gap{gaps.length === 1 ? '' : 's'} in the data behind this page</summary><ul>{gaps.map((g) => <li key={g}>{g}</li>)}</ul></details>}
    </>}
    {state === 'ready' && <p className="rt-disclaimer">Researched {when(row?.researched_at ?? brief?.finished_at ?? null)}. Decision support, not investment advice.
      {onOpenResearch && <> <button type="button" className="rt-link" onClick={() => onOpenResearch(instrumentId)}>Open the full {symbol} report ›</button></>}</p>}
  </div>;
}

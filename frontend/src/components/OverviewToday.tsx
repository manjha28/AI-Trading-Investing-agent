import { useEffect, useState } from 'react';
import { apiRequest } from '../api';
import { TrackRecord } from './TrackRecord';

type Bucket = 'buy' | 'setup_waiting' | 'radar' | 'hold' | 'no_new_entry' | 'stale_data' | 'not_enough_data';
type TodayRow = { instrument_id: string; symbol: string; name: string; held: boolean; action: string; price?: { change_pct: string | null; stale: boolean } | null };
type TodayReport = { as_of: string; counts: Record<Bucket, number>; buckets: Partial<Record<Bucket, TodayRow[]>>; disclaimer?: string };

const SHOWN = 3;
const SECTIONS: { key: string; title: string; hint: string; buckets: Bucket[]; empty: string }[] = [
  { key: 'ready', title: 'Ready or waiting for an entry', hint: 'Stocks whose setup is complete, or one condition away.', buckets: ['buy', 'setup_waiting'], empty: 'None today.' },
  { key: 'radar', title: 'On the radar', hint: 'Worth watching; not a buy yet.', buckets: ['radar'], empty: 'None today.' },
  { key: 'hold', title: 'Holding', hint: 'Stocks you hold, with the latest research view.', buckets: ['hold'], empty: 'No held stock has research yet.' },
];

const pct = (p: string | null | undefined) => (p === null || p === undefined || p === '' ? '—' : `${Number(p) >= 0 ? '+' : ''}${Number(p).toFixed(2)}%`);
const asOf = (iso: string) => new Intl.DateTimeFormat('en-GB', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'Asia/Kolkata' }).format(new Date(iso));

/** The first thing on Overview: today's research from the stored daily report, a few names per group, each opening its full research. Figures come from the report as stored; nothing is computed here. */
export function TodayPanel({ onOpenResearch, onSeeAll }: { onOpenResearch: (instrumentId: string) => void; onSeeAll: () => void }) {
  const [report, setReport] = useState<TodayReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const load = () => {
    setLoading(true);
    const need: Bucket[] = ['buy', 'setup_waiting', 'radar', 'hold'];
    Promise.all(need.map((b) => apiRequest<TodayReport>(`/research/daily-report?compact=true&bucket=${b}&limit=${SHOWN}`)))
      .then((parts) => {
        const first = parts[0];
        const buckets: TodayReport['buckets'] = {};
        need.forEach((b, i) => { buckets[b] = parts[i].buckets?.[b] ?? []; });
        setReport({ as_of: first.as_of, counts: first.counts, buckets, disclaimer: first.disclaimer });
        setError(null);
      })
      .catch((e: unknown) => setError(e instanceof Error && e.message ? e.message : 'Today\'s research could not be loaded.'))
      .finally(() => setLoading(false));
  };
  useEffect(load, []);

  const needsCare = report ? (report.counts.no_new_entry ?? 0) + (report.counts.stale_data ?? 0) + (report.counts.not_enough_data ?? 0) : 0;
  return (
    <section className="today" aria-label="Today's research">
      <header className="today-head">
        <div><h2>Today's research</h2><small>{report ? `Report as of ${asOf(report.as_of)} IST` : 'Loading the stored report'}</small></div>
        <button type="button" className="secondary-button" onClick={onSeeAll}>Open full research</button>
      </header>
      {error && <p className="error-message" role="alert">{error} <button type="button" className="text-button" onClick={load}>Retry</button></p>}
      {loading && !report && <p className="ui-muted" role="status">Loading today's research…</p>}
      {report && (
        <div className="today-grid">
          {SECTIONS.map((s) => {
            const rows = s.buckets.flatMap((b) => report.buckets[b] ?? []).slice(0, SHOWN);
            const total = s.buckets.reduce((n, b) => n + (report.counts[b] ?? 0), 0);
            return (
              <article key={s.key} className="today-col" aria-label={s.title}>
                <h3>{s.title} <span className="today-n">{total}</span></h3>
                <p className="today-hint">{s.hint}</p>
                {rows.length === 0 ? <p className="today-empty">{s.empty}</p> : (
                  <ul>{rows.map((r) => (
                    <li key={r.instrument_id}>
                      <button type="button" onClick={() => onOpenResearch(r.instrument_id)} aria-label={`${r.symbol}, open research`}>
                        <b>{r.symbol}</b><span className="today-name">{r.name}</span>
                        <span className={`today-chg${r.price?.stale ? ' stale' : ''}`}>{pct(r.price?.change_pct)}{r.price?.stale ? ' · old' : ''}</span>
                      </button>
                    </li>))}</ul>
                )}
                {total > rows.length && <button type="button" className="text-button" onClick={onSeeAll}>+{total - rows.length} more</button>}
              </article>
            );
          })}
        </div>
      )}
      {report && needsCare > 0 && <p className="today-care">{needsCare} stock{needsCare === 1 ? '' : 's'} on your lists {needsCare === 1 ? 'is' : 'are'} not actionable today (no new entry, old data, or not enough data). <button type="button" className="text-button" onClick={onSeeAll}>See why</button></p>}
      <TrackRecord />
      <p className="today-foot">Decision support, not investment advice.</p>
    </section>
  );
}

export type SetupFacts = { twoFactorEnabled: boolean; brokerConnected: boolean; hasPortfolio: boolean; hasWatchlist: boolean };
const KEY = 'nexus-getting-started-closed';

/** Four steps that make the app useful, shown until they are done or dismissed. Each step says what it unlocks and opens the page where it is done. */
export function GettingStarted({ facts, go }: { facts: SetupFacts; go: (target: 'security' | 'brokers' | 'portfolio' | 'market-watch' | 'zone-board') => void }) {
  const [closed, setClosed] = useState(() => { try { return window.localStorage.getItem(KEY) === '1'; } catch { return false; } });
  const steps = [
    { done: facts.twoFactorEnabled, title: 'Turn on two-factor sign-in', why: 'Required before any broker connection.', target: 'security' as const },
    { done: facts.brokerConnected, title: 'Connect your Dhan account', why: 'Reads your holdings so research and zones are about what you own.', target: 'brokers' as const },
    { done: facts.hasPortfolio, title: 'Create a portfolio', why: 'Your ledger and profit figures come from the trades you record.', target: 'portfolio' as const },
    { done: facts.hasWatchlist, title: 'Add stocks to your watchlist', why: 'Each stock added is researched overnight and appears in Today\'s research.', target: 'market-watch' as const },
  ];
  const doneCount = steps.filter((s) => s.done).length;
  if (closed || doneCount === steps.length) return null;
  const close = () => { setClosed(true); try { window.localStorage.setItem(KEY, '1'); } catch { /* a blocked store only means it shows again */ } };
  return (
    <section className="getting-started" aria-label="Getting started">
      <header><h2>Get set up <small>{doneCount} of {steps.length} done</small></h2><button type="button" className="text-button" onClick={close}>Hide</button></header>
      <ol>{steps.map((s) => (
        <li key={s.title} className={s.done ? 'done' : ''}>
          <span className="gs-mark" aria-hidden="true">{s.done ? '✓' : ''}</span>
          <div><b>{s.title}</b><small>{s.done ? 'Done' : s.why}</small></div>
          {!s.done && <button type="button" className="secondary-button" onClick={() => go(s.target)}>Open</button>}
        </li>))}
      </ol>
      <p className="gs-more">Then try the <button type="button" className="text-button" onClick={() => go('zone-board')}>Zone board</button> for price areas where strong moves began.</p>
    </section>
  );
}

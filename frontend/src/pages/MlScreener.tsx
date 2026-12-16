import { useCallback, useEffect, useMemo, useState } from 'react';
import { apiRequest } from '../api';
import { Banner, Chip, DataTable, EmptyState, ScoreBar, Sheet, type Column } from '../components/ui/kit';
import { formatIST } from '../lib/format';

type LensBreakdown = { raw_score: number | null; zscore: number | null; weight_used: number };
type Item = {
  symbol: string; instrument_id: string; rank: number | null; composite_score: number | null; coverage: number;
  lens_breakdown: Record<string, LensBreakdown>; archetype: string | null; brief_created_at: string;
};
type Resp = {
  enabled: boolean; as_of: string | null; model_version?: string | null; weighting: string; weighting_version: string;
  data_variant: string; universe_count: number; researched_count: number; items: Item[];
  methodology_note: string; disclaimer: string;
};

const LENS_LABEL: Record<string, string> = {
  fundamental: 'Fundamental', technical: 'Technical', financial_trends: 'Financial trends',
  news_sentiment: 'News & sentiment', valuation: 'Valuation',
};

// Cached for the session: switching tabs away and back never refetches.
let cache: Resp | null = null;
export function clearMlScreenerCache() { cache = null; }

export function MlScreener() {
  const [data, setData] = useState<Resp | null>(cache);
  const [error, setError] = useState<unknown>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);

  const load = useCallback(() => {
    setError(null);
    setRefreshing(true);
    return apiRequest<Resp>('/research/screener?weighting=equal&data_variant=full')
      .then((r) => { cache = r; setData(r); })
      .catch((e: unknown) => setError(e))
      .finally(() => setRefreshing(false));
  }, []);
  useEffect(() => { if (!cache) load(); }, [load]);

  const items = useMemo(() => data?.items ?? [], [data]);
  const activeLenses = useMemo(() => (items[0] ? Object.keys(items[0].lens_breakdown) : []), [items]);

  const columns: Column<Item>[] = useMemo(() => [
    { key: 'rank', header: 'Rank', align: 'right', sortValue: (i) => i.rank, render: (i) => i.rank ?? '—' },
    { key: 'symbol', header: 'Stock', sticky: true, sortValue: (i) => i.symbol, render: (i) => <strong>{i.symbol}</strong> },
    { key: 'composite', header: 'Composite score', align: 'right', firstSort: 'desc', title: 'Weighted sum of z-scored lenses, scaled down by the share of lenses scored (missing data never lifts a stock) - not a 0-100 score, and not a return forecast',
      sortValue: (i) => i.composite_score, render: (i) => (i.composite_score === null ? '—' : i.composite_score.toFixed(2)) },
    ...activeLenses.map((lens): Column<Item> => ({
      key: lens, header: LENS_LABEL[lens] ?? lens, title: LENS_LABEL[lens] ?? lens,
      sortValue: (i) => i.lens_breakdown[lens]?.raw_score ?? null,
      render: (i) => <ScoreBar value={i.lens_breakdown[lens]?.raw_score ?? null} label={LENS_LABEL[lens] ?? lens} naReason="Not scored for this stock today" />,
    })),
    { key: 'coverage', header: 'Coverage', align: 'right', sortValue: (i) => i.coverage, render: (i) => `${Math.round(i.coverage * 100)}%` },
  ], [activeLenses]);

  return (
    <section aria-label="Strength ranking" className="mb-page">
      <header className="mb-head">
        <h3>Strength ranking (screener)</h3>
        <div className="ui-row"><span className="ui-muted">
          {data?.as_of ? `As of ${formatIST(data.as_of)}` : 'As of —'}{data?.model_version ? ` · ${data.model_version}` : ''}
        </span><button className="rt-btn rt-ghost" type="button" onClick={() => void load()} disabled={refreshing}>{refreshing ? 'Refreshing…' : 'Refresh ranking'}</button></div>
      </header>
      <Banner tone="info">
        This ranks today&rsquo;s already-researched stocks against each other on the same lenses used elsewhere in Research
        (fundamentals, technicals, financial trends, news, valuation) &mdash; it does not predict returns and is not a buy
        signal. A high rank means &ldquo;relatively stronger than peers today,&rdquo; not &ldquo;will go up.&rdquo;
      </Banner>
      {data && (
        <p className="ui-muted" role="status">
          {data.researched_count} of {data.universe_count} stocks in the universe have a current research brief and could be ranked.
        </p>
      )}
      <DataTable caption="ML screener" columns={columns} rows={items} rowKey={(i) => i.instrument_id} virtualiseAbove={40}
        loading={!data && !error} error={error} onRetry={load}
        selectedKey={items.find((i) => i.symbol === selected)?.instrument_id ?? null} onRowClick={(i) => setSelected(i.symbol)}
        empty={<EmptyState>No stocks are ranked yet - the universe needs at least one completed research run.</EmptyState>} />
      <p className="ui-muted">{data?.disclaimer} {data?.methodology_note}</p>
      <Sheet open={selected !== null} onClose={() => setSelected(null)} title={selected ?? ''}>
        {selected && (() => {
          const item = items.find((i) => i.symbol === selected);
          if (!item) return null;
          return (
            <>
              <div className="ui-row"><Chip tone="info">Rank {item.rank ?? '—'}</Chip><span className="ui-muted">Composite {item.composite_score?.toFixed(2) ?? '—'}</span></div>
              <p className="ui-muted">Why this stock ranked where it did, lens by lens (higher z-score = stronger than today&rsquo;s peer universe on that lens):</p>
              <ul className="mb-checks">
                {Object.entries(item.lens_breakdown).map(([lens, b]) => (
                  <li key={lens}><strong>{LENS_LABEL[lens] ?? lens}</strong> <span className="ui-muted">raw {b.raw_score ?? 'n/a'} · z {b.zscore?.toFixed(2) ?? 'n/a'} · weight {(b.weight_used * 100).toFixed(0)}%</span></li>
                ))}
              </ul>
            </>
          );
        })()}
      </Sheet>
    </section>
  );
}

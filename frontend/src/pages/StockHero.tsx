import { useEffect, useState } from 'react';
import { apiRequest } from '../api';
import { inr, when, type Row } from './DailyReport';
import { EngineSummary } from './EngineSummary';
import type { Brief, HorizonKey, Instrument } from './researchTypes';
import { formatIST } from '../lib/formatIST';

const NAME: Record<HorizonKey, string> = { swing: 'Swing', positional: 'Positional', long_term: 'Long-term' };
type Props = {
  instrument: Instrument; brief: Brief | null; horizon: HorizonKey; onHorizon: (h: HorizonKey) => void; busy: boolean; watched: boolean;
  onRun: () => void; onRefresh: () => void; onToggleWatch: () => void;
  loading?: boolean; loadError?: string | null; onRetry?: () => void;
};

/** Top of the stock page: who it is, the verdict on each horizon, and (for a buy) confidence and levels. Numbers come from the stored report only. */
export function StockHero({ instrument, brief, horizon, onHorizon, busy, watched, onRun, onRefresh, onToggleWatch, loading = false, loadError = null, onRetry }: Props) {
  const sections = brief?.sections as (Brief['sections'] & { market_data_recovery?: { history?: { reason?: string | null; bars_before?: number | null; bars_after?: number | null }; latest_candle?: { status?: string; reason?: string | null; persisted?: boolean | null } } }) | undefined;
  const candleStatus = sections?.market_data_recovery?.latest_candle?.status;
  const current = sections?.technicals?.status === 'available' && candleStatus !== 'stale' && candleStatus !== 'missing';
  const priceLabel = candleStatus === 'provisional' ? 'Price data provisional' : candleStatus === 'official' ? 'Price data current' : current ? 'Price data current' : `Price data ${(sections?.technicals?.status ?? 'unavailable').replaceAll('_', ' ')}`;
  const close = sections?.technicals?.latest_close;
  const [row, setRow] = useState<Row | null>(null);           // engine v4's call and confidence come from the stored daily report row
  const [catchingUp, setCatchingUp] = useState(false);
  const briefDone = brief?.finished_at ?? brief?.created_at ?? null;
  useEffect(() => {
    // After a run by hand the stored report is rebuilt in the background: keep asking (about every 5 s, up to 2 minutes)
    // until the report row carries this run, so the verdict cards never stay on the older research.
    let live = true;
    let tries = 0;
    let timer: number | undefined;
    setRow(null);
    const behind = (r: Row) => !!briefDone && (!r.researched_at || Date.parse(r.researched_at) + 1000 < Date.parse(briefDone));
    const load = () => {
      void apiRequest<Row>(`/research/daily-report/${instrument.id}`).then((r) => {
        if (!live) return;
        setRow(r);
        const waiting = behind(r) && tries < 24;
        setCatchingUp(waiting);
        if (waiting) { tries += 1; timer = window.setTimeout(load, 5000); }
      }).catch(() => { if (live) setCatchingUp(false); });
    };
    load();
    return () => { live = false; if (timer) window.clearTimeout(timer); };
  }, [instrument.id, brief?.run_id, briefDone]);
  const engineOn = !!row?.engine?.horizons?.[horizon];
  return <section className="rt-stock" aria-label="Stock summary">
    <header className="rt-stock-head">
      <div className="rt-stock-id">
        <h2>{instrument.symbol}</h2>
        <span className="rt-name">{instrument.display_name} · {instrument.venue}{instrument.is_synthetic ? ' · synthetic' : ''}</span>
        <div className="rt-chips">
          {brief && <span className={`rt-chip ${current && candleStatus !== 'provisional' ? 'rt-chip-ok' : 'rt-chip-warn'}`}>{priceLabel}</span>}
          <span className="rt-chip">Researched {when(brief?.finished_at ?? brief?.created_at ?? null)}</span>
        </div>
      </div>
      <div className="rt-stock-price">{close ? <><small>Last close</small><b>{inr(close)}</b></> : null}</div>
      <div className="rt-stock-actions">
        <button className="rt-btn rt-primary" type="button" onClick={onRun} disabled={busy}>{busy ? 'Researching…' : brief ? 'Re-run research' : 'Run research'}</button>
        {!instrument.is_synthetic && <button className="rt-btn rt-ghost" type="button" onClick={onRefresh} disabled={busy}>Refresh price data</button>}
        <button className="rt-btn rt-ghost" type="button" onClick={onToggleWatch}>{watched ? 'Unwatch' : 'Watch'}</button>
      </div>
    </header>
    {brief && !current && (sections?.market_data_recovery?.latest_candle?.reason || sections?.market_data_recovery?.history?.reason) && <p className="rt-alert" role="status">
      <b>Why price data is not current:</b> {sections?.market_data_recovery?.latest_candle?.reason ?? sections?.market_data_recovery?.history?.reason} Re-run research or use Refresh price data to retry.</p>}
    {!brief && loading && <div className="rt-card rt-empty-state" role="status" aria-busy="true"><p>Loading the research report…</p></div>}
    {!brief && !loading && (loadError || instrument.card_researched_at) && <div className="rt-card rt-empty-state" role="alert"><h3>Could not load the report (network or server error).</h3>
      <p>{instrument.card_researched_at ? `Researched ${formatIST(instrument.card_researched_at)}, but the report could not be loaded. ` : ''}{loadError ?? 'The server returned no report for this research run.'}</p>{onRetry && <button className="rt-btn" type="button" onClick={onRetry}>Retry</button>}</div>}
    {!brief && !loading && !loadError && !instrument.card_researched_at && <div className="rt-card rt-empty-state"><h3>No research report yet</h3><p>Run research to see the latest verdict for {instrument.symbol} across the available horizons.</p></div>}
    {catchingUp && <p className="rt-note" role="status">Updating the verdict with the research you just ran…</p>}
    {row && engineOn && <EngineSummary row={row} horizon={horizon} onHorizon={onHorizon} />}
    {row && !engineOn && <p className="rt-note" role="status">No current verdict is available for the {NAME[horizon].toLowerCase()} horizon.</p>}
    <p className="rt-disclaimer">Decision support, not investment advice. Levels are not orders.</p>
  </section>;
}

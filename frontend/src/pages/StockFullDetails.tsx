import { useEffect, useState } from 'react';
import { apiRequest } from '../api';
import { inr, type Row } from './DailyReport';
import { EngineSummary } from './EngineSummary';
import { ResearchBriefView } from './ResearchReport';
import type { Brief, HorizonKey, Instrument } from './researchTypes';
import './research.css';

/** Everything the app knows about one stock, from the same stored research the Research page uses: the call and confidence, levels, fundamentals, technicals, news and data quality. */
export function StockFullDetails({ instrumentId, symbol, name, onOpenResearch }: { instrumentId: string; symbol: string; name: string; onOpenResearch?: (id: string) => void }) {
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
      const gotBrief = b.status === 'fulfilled' && b.value ? b.value : null;
      setRow(gotRow); setBrief(gotBrief);
      const head = gotRow?.engine?.headline?.horizon;
      if (head) setHorizon(head as HorizonKey);
      setState(gotRow || gotBrief ? 'ready' : 'none');
    });
    return () => { active = false; };
  }, [instrumentId]);
  const instrument: Instrument = { id: instrumentId, symbol, display_name: name, venue: 'NSE', is_synthetic: false };
  return <div className="rt-root watch-details" aria-label={`${symbol} full details`}>
    {onOpenResearch && <p className="rt-note"><button type="button" className="rt-link" onClick={() => onOpenResearch(instrumentId)}>Open {symbol} on the Research page ›</button></p>}
    {state === 'loading' && <div className="table-empty" aria-busy="true">Loading the research for {symbol}…</div>}
    {state === 'none' && <div className="table-empty">No research for {symbol} yet. It is researched automatically once it is in your universe.</div>}
    {row && <EngineSummary row={row} horizon={horizon} onHorizon={setHorizon} />}
    {row && !row.engine && <p className="rt-note">{row.action}{row.last_close ? ` · last close ${inr(row.last_close)}` : ''}</p>}
    {brief?.sections && <ResearchBriefView brief={brief} instrument={instrument} horizon={horizon} onHorizon={setHorizon} engineShown={!!row?.engine} />}
  </div>;
}

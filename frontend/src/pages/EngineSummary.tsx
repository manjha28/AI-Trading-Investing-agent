import { EngineWhy, Ladder, when, type Row } from './DailyReport';
import type { HorizonKey } from './researchTypes';

const HZ: Record<string, string> = { swing: 'Swing', positional: 'Positional', long_term: 'Long-term' };
const ORDER = ['swing', 'positional', 'long_term'] as const;

/** The current verdict on each horizon. Shared by the stock page and Market watch. */
export function EngineSummary({ row, horizon, onHorizon }: { row: Row; horizon: string; onHorizon: (h: HorizonKey) => void }) {
  const eng = row.engine?.horizons?.[horizon];
  if (!row.engine || !eng) return null;
  const levels = row.levels?.[horizon];
  return <section className="rt-card rt-engine" aria-label="Recommendation">
    <div className="rt-hz" role="tablist" aria-label="Horizon">
      {ORDER.map((h) => { const e = row.engine?.horizons?.[h]; return <button key={h} type="button" role="tab" aria-selected={horizon === h} className={`rt-hz-card${horizon === h ? ' active' : ''}`} title={e?.why?.join(' ') || undefined} onClick={() => onHorizon(h)}>
        <small>{HZ[h]}</small><b>{e?.label ?? '—'}</b>{e?.score != null && <span>Score {Math.round(e.score)}/100</span>}</button>; })}
    </div>
    <div><b>{HZ[horizon]}: {eng.label}</b>{(eng.why ?? []).slice(0, 1).map((w) => <p key={w} className="rt-note">{w}</p>)}</div>
    {levels?.status === 'available' && <Ladder levels={levels} lastClose={row.last_close} />}
    <details className="rt-fold rt-why"><summary>Why this verdict?</summary><EngineWhy eng={eng} held={row.held} /></details>
    <p className="rt-disclaimer">Researched {when(row.researched_at)}. Decision support, not investment advice.</p>
  </section>;
}

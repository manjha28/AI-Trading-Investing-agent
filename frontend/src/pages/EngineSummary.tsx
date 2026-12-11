import { bandClass, ConfidenceRing, EngineWhy, Ladder, when, type Row } from './DailyReport';
import type { HorizonKey } from './researchTypes';

const HZ: Record<string, string> = { swing: 'Swing', positional: 'Positional', long_term: 'Long-term' };
const ORDER = ['swing', 'positional', 'long_term'] as const;

/** Engine v4's call on each horizon with its one confidence score; the "why" folds out. Shared by the stock page and Market watch. */
export function EngineSummary({ row, horizon, onHorizon }: { row: Row; horizon: string; onHorizon: (h: HorizonKey) => void }) {
  const eng = row.engine?.horizons?.[horizon];
  if (!row.engine || !eng) return null;
  const levels = row.levels?.[horizon];
  return <section className="rt-card rt-engine" aria-label="Recommendation">
    <div className="rt-hz" role="tablist" aria-label="Horizon">
      {ORDER.map((h) => { const e = row.engine?.horizons?.[h]; return <button key={h} type="button" role="tab" aria-selected={horizon === h} className={`rt-hz-card rt-hz-${e?.band && e.confidence != null ? bandClass(e.band) : 'mute'}${horizon === h ? ' active' : ''}`} onClick={() => onHorizon(h)}>
        <small>{HZ[h]}</small><b>{e?.label ?? '—'}</b><span>{e?.confidence == null ? 'No score' : `Confidence ${e.confidence}`}</span></button>; })}
    </div>
    <div className="rt-conf-row"><ConfidenceRing eng={eng} /><div><b>{HZ[horizon]}: {eng.label}</b>{(eng.why ?? []).slice(0, 1).map((w) => <p key={w} className="rt-note">{w}</p>)}</div></div>
    {levels?.status === 'available' && <Ladder levels={levels} lastClose={row.last_close} />}
    <details className="rt-fold rt-why"><summary>{eng.confidence == null ? 'Why no score?' : `Why confidence ${eng.confidence}?`}</summary><EngineWhy eng={eng} /></details>
    <p className="rt-disclaimer">Researched {when(row.researched_at)}. Decision support, not investment advice.</p>
  </section>;
}

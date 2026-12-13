import { useEffect, useState } from 'react';
import { apiRequest } from '../api';

type Validation = { passed: boolean; auc: number | null; brier: number | null; brier_base_rate: number | null; n_test: number; window: [string, string] | null; note?: string };
type EngineModel = { version: string; weights: Record<string, number>; labels: Record<string, string>; min_auc: number; buy_min_confidence: number; built_at: string | null; sample?: { first?: string | null; last?: string | null } | null;
  horizons: Record<string, { n: number | null; base_rate: number | null; validation: Validation | null }>; disclaimer: string;
  wide?: { version: string; built_at: string | null; sample?: { universe?: string } | null; horizons: Record<string, { n: number | null; stocks: number | null; validation: (Validation & { top_decile_win_rate?: number | null; base_rate_tested?: number | null }) | null;
    card?: { n: number | null; validation: (Validation & { avg_r_top_decile?: number | null; avg_r_all?: number | null }) | null } }> } | null };

const day = (d: string) => new Date(d).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'Asia/Kolkata' });

/** What the model learned from (the date range of its past setups) and when it was built: the build date is not the data's date. */
export function trainingNote(m: Pick<EngineModel, 'built_at' | 'sample'>): string {
  const range = m.sample?.first && m.sample?.last ? `Learned from past setups (counted per horizon above) that started between ${day(m.sample.first)} and ${day(m.sample.last)}; newer setups join once their outcome is known.` : '';
  return [range, m.built_at ? `Model built ${day(m.built_at)}.` : ''].filter(Boolean).join(' ');
}

const HZ: Record<string, string> = { swing: 'Swing', positional: 'Positional', long_term: 'Long-term' };

/** One line for the Daily report: whether either trained model counts in today's scores, and its best test score against the mark. */
export function modelStatusLine(m: Pick<EngineModel, 'min_auc' | 'horizons' | 'wide'>): string {
  const all = [...Object.entries(m.wide?.horizons ?? {}), ...Object.entries(m.horizons ?? {})];
  const used = [...new Set(all.filter(([, z]) => z.validation?.passed).map(([h]) => HZ[h] ?? h))];
  if (used.length) return `Trained model: used in today's scores for ${used.join(', ')}.`;
  // A validation with a note was not a fair walk-forward test (e.g. long-term outcomes overlap), so its score is left out here.
  const aucs = all.filter(([, z]) => !z.validation?.note).map(([, z]) => z.validation?.auc).filter((a): a is number => typeof a === 'number');
  if (!aucs.length) return 'Trained model: not tested yet, so today\'s scores come from the rules only.';
  return `Trained model: learning, not used in today's scores yet. Best test score ${Math.max(...aucs).toFixed(2)}, needs ${m.min_auc}.`;
}

/** The Daily report's one line on the trained models, with a way to the full card. */
export function EngineModelStatus({ onOpen }: { onOpen: () => void }) {
  const [m, setM] = useState<EngineModel | null>(null);
  useEffect(() => { void apiRequest<EngineModel>('/research/engine-model').then(setM).catch(() => undefined); }, []);
  if (!m) return null;
  return <p className="rt-note">{modelStatusLine(m)} <button type="button" className="rt-link" onClick={onOpen}>See the model</button></p>;
}

/** How the one confidence score is built, and whether the trained model has earned a place in it yet. */
export function EngineModelCard() {
  const [m, setM] = useState<EngineModel | null>(null);
  const [error, setError] = useState('');
  useEffect(() => { void apiRequest<EngineModel>('/research/engine-model').then(setM).catch(() => setError('The model summary could not be loaded.')); }, []);
  if (error) return <p className="rt-alert" role="alert">{error}</p>;
  if (!m) return null;
  const hasCard = Object.values(m.wide?.horizons ?? {}).some((z) => z.card);
  return <section className="rt-card" aria-label="How the confidence score is built">
    <h3>How the confidence score is built</h3>
    <ul className="rt-parts">{Object.entries(m.weights).map(([k, w]) => <li key={k}><span>{m.labels[k] ?? k}</span><div className="rt-bar"><i style={{ width: `${w * 100 / 0.3}%` }} /></div><b>{Math.round(w * 100)}%</b></li>)}</ul>
    <p className="rt-note">Missing inputs pull the score toward 50. A buy with confidence under {m.buy_min_confidence} is shown as Watch. Every earlier version keeps running and feeds this score.</p>
    <h3>Trained model: pass marks before it counts</h3>
    <div className="table-scroll"><table><thead><tr><th>Horizon</th><th>Past setups</th><th>AUC (needs {m.min_auc})</th><th>Beats the base rate</th><th>Status</th></tr></thead>
      <tbody>{Object.entries(m.horizons).map(([h, z]) => { const v = z.validation; return <tr key={h}><td>{HZ[h] ?? h}</td><td>{z.n ?? '—'}</td><td>{v?.auc ?? '—'}</td>
        <td>{v?.brier == null || v.brier_base_rate == null ? '—' : v.brier < v.brier_base_rate ? 'Yes' : 'No'}</td>
        <td>{v?.passed ? 'Used in the score' : 'Learning, not used yet'}</td></tr>; })}</tbody></table></div>
    {Object.values(m.horizons).some((z) => z.validation?.note) && <p className="rt-note">{Object.entries(m.horizons).filter(([, z]) => z.validation?.note).map(([h, z]) => `${HZ[h] ?? h}: ${z.validation?.note}`).join(' ')}</p>}
    <p className="rt-note">Tested walk-forward: each period is predicted by a model trained only on setups that finished before it. {trainingNote(m)}</p>
    <h3>Wider model: every tracked stock, every week</h3>
    {!m.wide ? <p className="rt-note">Not trained yet. It trains on the server from the stored daily prices of every tracked stock, and counts only for a horizon that passes the same test.</p> : <>
      <div className="table-scroll"><table><thead><tr><th>Horizon</th><th>Rows</th><th>Stocks</th><th>AUC (needs {m.min_auc})</th><th>Top 10% won</th>{hasCard && <th>Card plan AUC</th>}<th>Status</th></tr></thead>
        <tbody>{Object.entries(m.wide.horizons).map(([h, z]) => { const v = z.validation; return <tr key={h}><td>{HZ[h] ?? h}</td><td>{z.n?.toLocaleString('en-IN') ?? '—'}</td><td>{z.stocks ?? '—'}</td><td>{v?.auc ?? '—'}</td>
          <td>{v?.top_decile_win_rate == null ? '—' : `${Math.round(v.top_decile_win_rate * 100)}% vs ${v.base_rate_tested == null ? '—' : Math.round(v.base_rate_tested * 100)}%`}</td>
          {hasCard && <td>{z.card?.validation?.auc ?? '—'}</td>}
          <td>{v?.passed ? 'Used in the score' : 'Learning, not used yet'}</td></tr>; })}</tbody></table></div>
      <p className="rt-note">A win is beating the median stock that day after costs. Where a horizon passes here, it stands in for the trained model above.{hasCard ? ' Card plan AUC: how well it picks the cards whose plan reached the first target before the stop.' : ''}
        {m.wide.sample?.universe ? ` Trained on ${m.wide.sample.universe}.` : ' Stocks that have since delisted are not in the stored prices, so results may read slightly better than they were.'}</p>
    </>}
    <p className="rt-disclaimer">{m.disclaimer}</p>
  </section>;
}

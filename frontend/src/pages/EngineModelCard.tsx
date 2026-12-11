import { useEffect, useState } from 'react';
import { apiRequest } from '../api';

type Validation = { passed: boolean; auc: number | null; brier: number | null; brier_base_rate: number | null; n_test: number; window: [string, string] | null; note?: string };
type EngineModel = { version: string; weights: Record<string, number>; labels: Record<string, string>; min_auc: number; buy_min_confidence: number; built_at: string | null;
  horizons: Record<string, { n: number | null; base_rate: number | null; validation: Validation | null }>; disclaimer: string };

const HZ: Record<string, string> = { swing: 'Swing', positional: 'Positional', long_term: 'Long-term' };

/** How the one confidence score is built, and whether the trained model has earned a place in it yet. */
export function EngineModelCard() {
  const [m, setM] = useState<EngineModel | null>(null);
  const [error, setError] = useState('');
  useEffect(() => { void apiRequest<EngineModel>('/research/engine-model').then(setM).catch(() => setError('The model summary could not be loaded.')); }, []);
  if (error) return <p className="rt-alert" role="alert">{error}</p>;
  if (!m) return null;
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
    <p className="rt-note">Tested walk-forward: each period is predicted by a model trained only on setups that finished before it. {m.built_at ? `Trained ${new Date(m.built_at).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'Asia/Kolkata' })}.` : ''}</p>
    <p className="rt-disclaimer">{m.disclaimer}</p>
  </section>;
}

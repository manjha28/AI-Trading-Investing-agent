import { useEffect, useState } from 'react';
import { apiRequest } from '../api';

type Cohort = { t0: string; n: number; positives: number; base_rate: number; auc: number | null; top_hit_rate: number; lift: number | null; baseline_lift: number | null };
type Summary = { test_cohorts: number; mean_auc: number | null; mean_lift: number | null; mean_baseline_lift: number | null; mean_base_rate: number | null; passed: boolean; checks: Record<string, boolean> };
type Item = { symbol: string; probability: number; percentile: number; mcap_cr: number | null; drivers: string[]; missing_share: number };
export type MultibaggerML = {
  state: 'not_trained' | 'learning' | 'passed'; version: string; built_at?: string | null; reason?: string | null; source?: string | null; statement_coverage?: number | null;
  label: { multiple: number | null; horizon_years: number | null }; labelled_rows?: number | null; labelled_cohorts?: number | null; positives?: number | null;
  validation?: Summary | null; cohorts?: Cohort[] | null; pass_criteria?: Record<string, number | boolean> | null; items: Item[]; scored?: number; universe?: number; as_of?: string | null; disclaimer: string;
};

const STATE: Record<MultibaggerML['state'], string> = {
  not_trained: 'Not trained yet',
  learning: 'Learning: did not pass its test, used nowhere',
  passed: 'Passed its test: still shadow until you decide to use it',
};
const CHECKS: Record<string, string> = {
  enough_cohorts: 'Enough test years', auc: 'Ranks winners above the rest (AUC)', lift: 'Top 10% finds multibaggers 1.5x as often', lift_consistency: 'That holds in most years',
  beats_baseline: 'Beats the simple small-and-cheap screen', wipeouts: 'Top 10% has no more wipeouts than average',
};
const pct = (x: number | null | undefined) => (x == null ? '—' : `${(x * 100).toFixed(1)}%`);

/** The ML multibagger scanner: what it predicts, whether its walk-forward test passed, and (once trained) today's top scores. Learning mode: nothing else uses it. */
export function MultibaggerMLCard() {
  const [m, setM] = useState<MultibaggerML | null>(null);
  const [error, setError] = useState('');
  useEffect(() => { void apiRequest<MultibaggerML>('/research/multibagger-ml').then(setM).catch(() => setError('The ML scanner summary could not be loaded.')); }, []);
  if (error) return <p className="rt-alert" role="alert">{error}</p>;
  if (!m || !m.state) return null;
  const v = m.validation;
  const goal = m.label.multiple && m.label.horizon_years ? `${m.label.multiple}x or more within ${m.label.horizon_years} years` : 'a multibagger';
  return <section className="rt-card" aria-label="ML multibagger scanner">
    <h3>ML multibagger scanner <small className="ui-muted">{STATE[m.state]}</small></h3>
    <p className="rt-note">Learns from past stocks which facts, known at the time, came before a rise of {goal}. It is tested year by year on stocks it never saw, and only counts once it passes every check below.</p>
    {m.reason && <p className="rt-note" role="status">{m.reason}</p>}
    {v && v.test_cohorts > 0 && <>
      <h3>Walk-forward test</h3>
      <p className="rt-note">{v.test_cohorts} test years · base rate {pct(v.mean_base_rate)} · AUC {v.mean_auc ?? '—'} · top 10% lift {v.mean_lift ?? '—'}x (simple screen {v.mean_baseline_lift ?? '—'}x)</p>
      <ul className="rt-note">{Object.entries(v.checks).map(([k, ok]) => <li key={k}>{ok ? 'Pass' : 'Fail'}: {CHECKS[k] ?? k}</li>)}</ul>
      {m.cohorts && m.cohorts.length > 0 && <div className="table-scroll"><table aria-label="Test years"><thead><tr><th>From</th><th>Stocks</th><th>Multibaggers</th><th>AUC</th><th>Top 10% hit rate</th><th>Lift</th></tr></thead>
        <tbody>{m.cohorts.map((c) => <tr key={c.t0}><td>{c.t0}</td><td>{c.n}</td><td>{c.positives} ({pct(c.base_rate)})</td><td>{c.auc ?? '—'}</td><td>{pct(c.top_hit_rate)}</td><td>{c.lift ?? '—'}</td></tr>)}</tbody></table></div>}
    </>}
    {m.items.length > 0 && <>
      <h3>Today's highest scores{m.as_of ? ` (${m.as_of})` : ''}</h3>
      <div className="table-scroll"><table aria-label="ML multibagger scores"><thead><tr><th>Stock</th><th>Score</th><th>Percentile</th><th>Market cap (₹ cr)</th><th>Main reasons</th></tr></thead>
        <tbody>{m.items.map((i) => <tr key={i.symbol}><td><strong>{i.symbol}</strong></td><td>{pct(i.probability)}</td><td>{i.percentile}</td><td>{i.mcap_cr ?? '—'}</td>
          <td>{i.drivers.join(', ') || '—'}{i.missing_share > 0.3 ? ' · many inputs unknown' : ''}</td></tr>)}</tbody></table></div>
      <p className="rt-note">Score is the model's estimate of the chance of {goal}, ranked within the {m.scored ?? m.items.length} stocks of your universe that pass the size and liquidity floors.</p>
    </>}
    <p className="rt-disclaimer">{m.disclaimer}</p>
  </section>;
}

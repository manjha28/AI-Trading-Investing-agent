import { describe, expect, it } from 'vitest';
import { modelStatusLine, trainingNote } from './EngineModelCard';

describe('engine model training note', () => {
  it('says which dates the model learned from, apart from the day it was built', () => {
    const note = trainingNote({ built_at: '2026-12-11T18:51:04Z', sample: { first: '2020-03-23', last: '2026-07-03' } });
    expect(note).toBe('Learned from past setups (counted per horizon above) that started between 23 Mar 2020 and 3 Jul 2026; newer setups join once their outcome is known. Model built 12 Dec 2026.');
  });
  it('shows only the build date when the data range is unknown', () => {
    expect(trainingNote({ built_at: '2026-12-11T18:51:04Z', sample: null })).toBe('Model built 12 Dec 2026.');
  });
});

describe('engine model status line', () => {
  const v = (auc: number, passed = false) => ({ passed, auc, brier: null, brier_base_rate: null, n_test: 1, window: null });
  it('says the model is learning, with its best score and the mark, when nothing passed', () => {
    const line = modelStatusLine({ min_auc: 0.58, horizons: { swing: { n: 1, base_rate: 0.5, validation: v(0.53) } },
      wide: { version: 'w', built_at: null, horizons: { swing: { n: 1, stocks: 1, validation: v(0.552) }, long_term: { n: 1, stocks: 1, validation: v(0.529) } } } });
    expect(line).toBe("Trained model: learning, not used in today's scores yet. Best test score 0.55, needs 0.58.");
  });
  it('leaves out a score whose test was not a fair walk-forward test', () => {
    const line = modelStatusLine({ min_auc: 0.58, horizons: { long_term: { n: 1, base_rate: 0.5, validation: { ...v(0.633), note: 'Outcomes overlap' } } },
      wide: { version: 'w', built_at: null, horizons: { swing: { n: 1, stocks: 1, validation: v(0.551) } } } });
    expect(line).toBe("Trained model: learning, not used in today's scores yet. Best test score 0.55, needs 0.58.");
  });
  it('names the horizons where a model passed', () => {
    const line = modelStatusLine({ min_auc: 0.58, horizons: {}, wide: { version: 'w', built_at: null, horizons: { positional: { n: 1, stocks: 1, validation: v(0.6, true) } } } });
    expect(line).toBe("Trained model: used in today's scores for Positional.");
  });
});

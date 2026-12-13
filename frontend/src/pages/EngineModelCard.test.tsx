import { describe, expect, it } from 'vitest';
import { trainingNote } from './EngineModelCard';

describe('engine model training note', () => {
  it('says which dates the model learned from, apart from the day it was built', () => {
    const note = trainingNote({ built_at: '2026-12-11T18:51:04Z', sample: { first: '2020-03-23', last: '2026-07-03' } });
    expect(note).toBe('Learned from past setups (counted per horizon above) that started between 23 Mar 2020 and 3 Jul 2026; newer setups join once their outcome is known. Model built 12 Dec 2026.');
  });
  it('shows only the build date when the data range is unknown', () => {
    expect(trainingNote({ built_at: '2026-12-11T18:51:04Z', sample: null })).toBe('Model built 12 Dec 2026.');
  });
});

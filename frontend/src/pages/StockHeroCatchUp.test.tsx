import { act, cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('../api', () => ({ apiRequest: vi.fn(), ApiRequestError: class extends Error {} }));

import { apiRequest } from '../api';
import { StockHero } from './StockHero';
import type { Brief } from './researchTypes';

afterEach(() => { cleanup(); vi.useRealTimers(); vi.mocked(apiRequest).mockReset(); });

const base = { horizon: 'positional' as const, onHorizon: vi.fn(), busy: false, watched: false, onRun: vi.fn(), onRefresh: vi.fn(), onToggleWatch: vi.fn() };
const inst = { id: 'i1', symbol: 'AAA', display_name: 'Alpha Ltd', venue: 'NSE', is_synthetic: false };
const brief = { run_id: 'r2', finished_at: '2026-12-16T18:40:00Z', created_at: '2026-12-16T18:40:00Z', sections: {} } as unknown as Brief;

describe('StockHero after a research run by hand', () => {
  it('keeps asking for the report row until it carries the new run', async () => {
    vi.useFakeTimers();
    vi.mocked(apiRequest)
      .mockResolvedValueOnce({ instrument_id: 'i1', researched_at: '2026-12-16T11:31:00Z' } as never)
      .mockResolvedValueOnce({ instrument_id: 'i1', researched_at: '2026-12-16T18:40:00Z' } as never);
    render(<StockHero {...base} instrument={inst} brief={brief} />);
    await act(async () => { await Promise.resolve(); });
    expect(screen.getByText('Updating the verdict with the research you just ran…')).toBeTruthy();
    await act(async () => { vi.advanceTimersByTime(5000); await Promise.resolve(); await Promise.resolve(); });
    expect(vi.mocked(apiRequest)).toHaveBeenCalledTimes(2);
    expect(screen.queryByText('Updating the verdict with the research you just ran…')).toBeNull();
  });
});

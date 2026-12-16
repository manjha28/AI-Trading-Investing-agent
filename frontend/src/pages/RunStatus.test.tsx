import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('../api', () => ({ apiRequest: vi.fn(() => new Promise(() => undefined)), ApiRequestError: class extends Error {} }));

import { RunStatus } from './Research';
import type { BatchRunResult, Brief } from './researchTypes';

afterEach(cleanup);
const instrument = { id: 'i1', symbol: 'ABDL', display_name: 'ABDL', venue: 'NSE', is_synthetic: false };

describe('RunStatus', () => {
  it('says plainly while price history and research are still working', () => {
    const r: BatchRunResult = { instrument, brief: null, error: null, status: 'preparing', started_at: Date.now(), progress: [{ component: 'market_data_sync', state: 'running', detail: '', updated_at: new Date().toISOString() }] };
    const { rerender } = render(<RunStatus result={r} onCancel={vi.fn()} />);
    expect(screen.getByText('Updating price history…')).toBeTruthy();
    rerender(<RunStatus result={{ ...r, status: 'running', run_id: 'r1' }} onCancel={vi.fn()} />);
    expect(screen.getByText('Research running…')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Cancel run' })).toBeTruthy();
  });
  it('says when it finished, and when a recent run was shown instead of a new one', () => {
    const started = Date.parse('2026-12-16T18:40:00Z');
    const fresh = { finished_at: '2026-12-16T18:41:10Z' } as unknown as Brief;
    const { rerender } = render(<RunStatus result={{ instrument, brief: fresh, error: null, status: 'complete', started_at: started }} onCancel={vi.fn()} />);
    expect(screen.getByText('Research finished')).toBeTruthy();
    const old = { finished_at: '2026-12-16T18:37:00Z' } as unknown as Brief;
    rerender(<RunStatus result={{ instrument, brief: old, error: null, status: 'complete', started_at: started, reused: true }} onCancel={vi.fn()} />);
    expect(screen.getByText('Research was already run a few minutes ago')).toBeTruthy();
  });
});

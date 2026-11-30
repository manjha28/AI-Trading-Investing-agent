import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { EpesPaper } from './EpesPaper';

const { apiRequest } = vi.hoisted(() => ({ apiRequest: vi.fn() }));
vi.mock('../api', () => ({ apiRequest, ApiRequestError: class extends Error {} }));
afterEach(() => { cleanup(); apiRequest.mockReset(); });

describe('EpesPaper (TEST DATA)', () => {
  it('says there is no verdict, shows too few, and offers no live control', async () => {
    apiRequest.mockResolvedValue({ label: 'x', code_hash: 'a', frozen_on: '2026-11-30', rule: 'Retired if research fails.', disclaimer: 'Hypothetical.',
      summary: { events: 3, coins_with_events: 2, entries: 0, by_exit: [{ exit: 'X1', closed: 0, open: 0 }] } });
    render(<EpesPaper />);
    expect(await screen.findByText(/Paper only · no verdict yet/)).toBeTruthy();
    expect(screen.getByText(/Pump events 3 on 2 coins/)).toBeTruthy();
    expect(screen.getAllByText('too few').length).toBe(3);
    expect(screen.queryByRole('button', { name: /live/i })).toBeNull();
  });
});

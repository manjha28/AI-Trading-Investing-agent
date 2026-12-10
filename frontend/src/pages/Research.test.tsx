import { afterEach, describe, expect, it, vi } from 'vitest';
import { render, screen, fireEvent, cleanup } from '@testing-library/react';
import { Research } from './Research';
import type { Instrument } from './researchTypes';

afterEach(cleanup);

vi.mock('../api', () => ({
  ApiRequestError: class ApiRequestError extends Error {},
  apiRequest: vi.fn((path: string) => {
    if (path.startsWith('/market-data/instruments/')) {
      return Promise.resolve<Instrument>({ id: 'id-NGLFINE', symbol: 'NGLFINE', display_name: 'NGL Fine-Chem', venue: 'NSE', is_synthetic: false });
    }
    return Promise.reject(new Error('not mocked'));
  }),
}));

describe('Research: open-from-zone-board back link', () => {
  it('shows "Back to Zone board" when opened from there, and returning it fires the callback', async () => {
    const onBack = vi.fn();
    render(<Research
      watchlist={[]}
      addInstrumentToWatchlist={async () => undefined}
      removeInstrumentFromWatchlist={async () => undefined}
      focus={{ instrumentId: 'id-NGLFINE', nonce: 1 }}
      backTo={{ label: 'Zone board', onBack }}
    />);
    const back = await screen.findByRole('button', { name: '← Back to Zone board' });
    fireEvent.click(back);
    expect(onBack).toHaveBeenCalledTimes(1);
  });

  it('shows no back link when not opened from the zone board', async () => {
    render(<Research
      watchlist={[]}
      addInstrumentToWatchlist={async () => undefined}
      removeInstrumentFromWatchlist={async () => undefined}
      focus={{ instrumentId: 'id-NGLFINE', nonce: 1 }}
    />);
    await screen.findByRole('heading', { name: 'NGLFINE' });
    expect(screen.queryByRole('button', { name: /Back to/ })).toBeNull();
  });
});

import { cleanup, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { TrackRecord } from './TrackRecord';

const mockApi = vi.hoisted(() => vi.fn());
vi.mock('../api', () => ({ apiRequest: mockApi }));
afterEach(() => { cleanup(); mockApi.mockReset(); });

// TEST DATA ONLY
const stats = (trades: number) => ({ trades, hit_rate: trades ? 0.4 : null, hit_ci95: trades ? [0.1, 0.7] : [null, null], net_r: null, net_r_ci95: [null, null] });
describe('TrackRecord', () => {
  it('states the sample size and says too few to judge under 100 trades; zero trades is not a rate', async () => {
    mockApi.mockResolvedValue({ available: true, as_of: '2026-12-01', short_horizon: { observations: 9, first_signal: '2026-11-22', by_horizon: { swing: { episodes: { all: stats(5) } }, positional: { episodes: { all: stats(0) } } } } });
    render(<TrackRecord />);
    await waitFor(() => expect(screen.getByText(/5 resolved · first target reached before the stop in 40% \(95% range 10%–70%\) · too few to judge \(needs 100\)/)).toBeTruthy());
    expect(screen.getByText('no buy verdict has resolved yet')).toBeTruthy();
    expect(screen.getByText(/Decision support, not investment advice/)).toBeTruthy();
  });
  it('does not call a record measured only once there are 100 trades', async () => {
    mockApi.mockResolvedValue({ available: true, short_horizon: { observations: 120, first_signal: '2026-11-22', by_horizon: { swing: { episodes: { all: stats(120) } } } } });
    render(<TrackRecord />);
    await waitFor(() => expect(screen.getByText(/120 resolved/)).toBeTruthy());
    expect(screen.queryByText(/too few to judge/)).toBeNull();
  });
  it('says plainly when there is no report yet or the request fails', async () => {
    mockApi.mockResolvedValueOnce({ available: false, message: 'No weekly forward-record report has been stored yet' });
    const { unmount } = render(<TrackRecord />);
    await waitFor(() => expect(screen.getByText(/No weekly forward-record report has been stored yet/)).toBeTruthy());
    unmount();
    mockApi.mockRejectedValueOnce(new Error('x'));
    render(<TrackRecord />);
    await waitFor(() => expect(screen.getByText('Track record is unavailable right now.')).toBeTruthy());
  });
});

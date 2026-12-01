import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { BrokersPage } from './BrokersPage';

const broker = (slug: string, name: string, extra: Record<string, unknown> = {}) => ({ slug, name, enabled: true, synthetic: false, connected: false, connection_status: 'not_connected', integration_status: 'setup_required', expires_at: null, last_synced_at: null, ...extra });
const brokers = [broker('mock', 'Mock Broker', { synthetic: true, integration_status: 'synthetic', enabled: true }), broker('zerodha', 'Zerodha'), broker('upstox', 'Upstox'),
  broker('dhan', 'Dhan', { connected: true, connection_status: 'connected', integration_status: 'available', last_synced_at: '2026-11-22T08:00:00Z', expires_at: '2026-11-23T08:00:00Z' })];
const posted: { path: string; body: string }[] = [];
vi.mock('../api', () => ({
  ApiRequestError: class extends Error {},
  apiRequest: (path: string, init?: { method?: string; body?: string }) => Promise.resolve(init?.method === 'POST' && posted.push({ path, body: init.body ?? '' }) ? {} : path === '/brokers' ? brokers : path === '/market-data/settings' ? { selected_provider: null, sources: [{ name: 'angel_one', label: 'Angel One', available: false, status: 'session_expired', expires_at: null }] }
    : path.includes('/account') ? { holdings: [], positions: [], funds: null, profile: null, order_history: [], trades: [], ledger: [] } : path.includes('reconciliation') ? { differences: [] } : {}),
}));
afterEach(cleanup);

describe('BrokersPage', () => {
  it('shows the connected broker first, hides the mock broker, and collapses unconfigured and expired brokers under Other brokers', async () => {
    render(<BrokersPage portfolioId="p1" />);
    await waitFor(() => expect(screen.getByRole('heading', { name: 'Dhan' })).toBeTruthy());
    const headings = screen.getAllByRole('heading', { level: 2 }).map((h) => h.textContent);
    expect(headings[0]).toBe('Dhan');
    expect(screen.queryByRole('heading', { name: 'Mock Broker' })).toBeNull();
    const others = screen.getByText(/Other brokers \(\d+\)/).closest('details')!;
    expect(others.hasAttribute('open')).toBe(false);
    expect(within(others).getByRole('heading', { name: 'Zerodha' })).toBeTruthy();
    expect(within(others).getByRole('heading', { name: 'Angel One SmartAPI' })).toBeTruthy();       // session expired: not a primary card
    expect(screen.getByText(/orders come only from Signals > Forward Test \(Dhan: 1 share, intraday\) and Crypto > Forward test \(Delta: 1 contract/)).toBeTruthy();
  });

  it('gives each Dhan login its own visible section and button, with the client ID filled in', async () => {
    const dhan = brokers[3] as Record<string, unknown>;
    Object.assign(dhan, { connected: false, connection_status: 'not_connected', client_id: '1100000000' });
    render(<BrokersPage portfolioId="p1" />);
    const totp = await screen.findByRole('form', { name: 'TOTP login' });
    const web = screen.getByRole('form', { name: 'Web login' });
    expect(totp.closest('details')).toBeNull();
    await waitFor(() => expect((within(totp).getByLabelText('Dhan client ID') as HTMLInputElement).value).toBe('1100000000'));
    expect((within(web).getByLabelText('Dhan client ID') as HTMLInputElement).value).toBe('1100000000');
    fireEvent.change(within(totp).getByLabelText('Dhan MPIN'), { target: { value: '123456' } });
    fireEvent.change(within(totp).getByLabelText('TOTP secret key'), { target: { value: '654321' } });
    const button = within(totp).getByRole('button', { name: 'Log in with TOTP' }) as HTMLButtonElement;
    expect(button.disabled).toBe(false);
    fireEvent.click(button);
    expect((await within(totp).findByRole('alert')).textContent).toContain('6-digit code');
    expect(posted.length).toBe(0);
    fireEvent.change(within(totp).getByLabelText('TOTP secret key'), { target: { value: 'JBSWY3DPEHPK3PXP' } });
    fireEvent.submit(totp);
    await waitFor(() => expect(posted.some((p) => p.path === '/brokers/dhan/auto-login')).toBe(true));
    expect(posted.some((p) => p.path === '/brokers/dhan/connect')).toBe(false);
  });
});

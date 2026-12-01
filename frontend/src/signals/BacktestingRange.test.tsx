import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Backtesting } from './Backtesting';

// test data: the built-in opening-range strategy's definition, as the API returns it
const definition = {"indicators": [{"alias": "orb", "params": {"minutes": 30, "buffer_pct": 40, "session_start": ""}, "indicator": "opening_range", "timeframe": "1m"}], "long_entry": {"op": "and", "type": "group", "label": null, "children": [{"op": ">", "left": {"kind": "price", "field": "close", "offset": 0, "timeframe": "5m"}, "type": "compare", "label": null, "right": {"ref": "orb", "kind": "indicator", "offset": 0, "output": "upper"}, "within": 1}]}, "short_entry": {"op": "and", "type": "group", "label": null, "children": [{"op": "<", "left": {"kind": "price", "field": "close", "offset": 0, "timeframe": "5m"}, "type": "compare", "label": null, "right": {"ref": "orb", "kind": "indicator", "offset": 0, "output": "lower"}, "within": 1}]}, "target": {"mode": "rr", "value": 2.0, "atr_length": 14}, "market": "equity_in", "universe": []};
const strategy = { id: 's1', name: 'Starter: Opening Range Breakout', kind: 'intraday', status: 'suspended', current_version: 4 };
const posted: Record<string, unknown>[] = [];
vi.mock('../api', () => ({
  ApiRequestError: class extends Error {},
  apiRequest: (path: string, init?: { method?: string; body?: string }) => {
    if (init?.method === 'POST' && path.endsWith('/backtests')) posted.push(JSON.parse(init.body ?? '{}'));
    return Promise.resolve(path.endsWith('/strategies/s1') ? { ...strategy, versions: [{ version: 4, definition }] } : path.includes('/backtests') ? [] : {});
  },
}));
afterEach(cleanup);

describe('Backtesting, opening range', () => {
  it('offers the buffer and the target for an opening-range strategy', async () => {
    render(<Backtesting meta={{ cost_profiles: [] } as never} strategies={[strategy] as never} instruments={[]} initialStrategyId={null} onUsed={() => undefined} />);
    const target = await screen.findByLabelText(/Target \(× risk\)/) as HTMLInputElement;
    expect(target.placeholder).toBe('2');
    expect((screen.getByLabelText(/Range buffer \(%\)/) as HTMLInputElement).placeholder).toBe('40');
    fireEvent.change(target, { target: { value: '1.5' } });
    await waitFor(() => expect(target.value).toBe('1.5'));
  });
});

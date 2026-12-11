import { describe, expect, it } from 'vitest';
import { referencePrice } from '../signals/LiveSignals';
import { position52 } from './MarketWatch';
import { concentration } from './Overview';

const h = (symbol: string, value: string | null) => ({ symbol, live_valuation: { market_value: value } });

describe('concentration', () => {
  it('flags a holding above 25% of the valued holdings and leaves unvalued ones out', () => {
    const out = concentration([h('AREM', '7700'), h('BBB', '1500'), h('CCC', '800'), h('DDD', null)]);
    expect(out.over.map((o) => o.symbol)).toEqual(['AREM']);
    expect(Math.round(out.over[0].pct)).toBe(77);
    expect(out.unvalued).toBe(1);
  });
  it('says nothing when no holding has a value', () => {
    expect(concentration([h('AAA', null)]).over).toEqual([]);
  });
});

import { journalCharges } from './Journal';

describe('journalCharges', () => {
  const t = (net: string | null, fees: string | null, exit: string | null = '2026-12-01T10:00:00Z', est = false) => ({ exit_time: exit, net_pnl: net, fees, fees_estimated: est });
  it('adds the charges back to show the result before charges', () => {
    const out = journalCharges([t('-100', '40'), t('250', '60', undefined, true), t(null, '5', null)]);
    expect(out).toEqual({ charges: 100, gross: 250, trades: 2, estimated: true });
  });
  it('is unknown when a closed trade has no charges', () => {
    expect(journalCharges([t('10', null)])).toBeNull();
  });
});

describe('signal and Market watch formatting', () => {
  it('prices NSE signals in 0.05 steps and drops stored trailing zeros elsewhere; unknown stays a dash', () => {
    expect(referencePrice('532.75000000', 'INR')).toBe('532.75');
    expect(referencePrice('101.52', 'INR')).toBe('101.50');
    expect(referencePrice('0.12345000', 'USD')).toBe('0.12345');
    expect(referencePrice(null, 'INR')).toBe('—');
  });
  it('places a price in its 52-week range and refuses a range it cannot trust', () => {
    const stats = { week52_high: '120', week52_low: '80', week52_reason: null, rel_volume: null, rel_volume_day: null, rel_volume_reason: null, delivery_pct: null, delivery_day: null, delivery_avg: null, delivery_reason: null };
    expect(position52('100', stats)).toBe(50);
    expect(position52('130', stats)).toBe(100);
    expect(position52('100', { ...stats, week52_high: null })).toBeNull();
    expect(position52(null, stats)).toBeNull();
  });
});

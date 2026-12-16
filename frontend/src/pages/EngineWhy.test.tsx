import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { EngineWhy } from './DailyReport';

describe('EngineWhy (engine v5)', () => {
  afterEach(cleanup);
  it('shows the fair value range, buy-below price, quality band and exit rules without scores', () => {
    render(<EngineWhy held eng={{ decision: 'buy_on_trigger', label: 'Wait for price', why: ['Business quality is high.'], quality: 'High',
      fair_value: { bear: '480', base: '650', bull: '870', buy_below: '552.5', implied_growth_pct: 8.4 },
      notes: ['Auditor and regulator filings are not checked yet; this verdict does not cover them.'], sell_triggers: ['Sales have fallen two years in a row.'],
      exits: ['Consider selling if the price runs above the top of the fair value range.'] }} />);
    expect(screen.getByText('High')).toBeTruthy();
    expect(screen.getByText(/to ₹870/)).toBeTruthy();
    expect(screen.getByText('Worth buying below')).toBeTruthy();
    expect(screen.getByText(/Sales have fallen two years in a row/)).toBeTruthy();
    expect(screen.getByText('When to exit')).toBeTruthy();
    expect(screen.queryByText(/score/i)).toBeNull();
  });

  it('keeps the plain reasons list for an older verdict', () => {
    render(<EngineWhy eng={{ decision: 'watch', label: 'Watch', why: ['No buy setup yet.'] }} />);
    expect(screen.getByText('No buy setup yet.')).toBeTruthy();
    expect(screen.queryByText('When to exit')).toBeNull();
  });
});

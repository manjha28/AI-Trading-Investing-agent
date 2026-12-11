import { useMemo } from 'react';
import { Chip, DataTable, type Column } from '../../components/ui/kit';
import type { StrengthBoard, StrengthRow } from './types';
import { signed } from './types';

type RankedRow = StrengthRow & { rank: number };

function List({ rows, tone, onSelectSymbol }: { rows: StrengthRow[]; tone: 'positive' | 'negative'; onSelectSymbol?: (symbol: string) => void }) {
  const ranked = useMemo(() => rows.map((r, i) => ({ ...r, rank: i + 1 })), [rows]);
  const columns: Column<RankedRow>[] = useMemo(() => [
    { key: 'rank', header: '#', align: 'right', sortValue: (r) => r.rank, render: (r) => r.rank },
    { key: 'symbol', header: 'Stock', sticky: true, sortValue: (r) => r.symbol, render: (r) => <strong>{r.symbol}</strong> },
    { key: 'change', header: 'From open', align: 'right', sortValue: (r) => r.change_pct, render: (r) => <span className={r.change_pct >= 0 ? 'pos' : 'neg'}>{signed(r.change_pct)}</span> },
    { key: 'strength', header: 'Strength', align: 'right', firstSort: tone === 'positive' ? 'desc' : 'asc',
      title: 'Move from open divided by the stock\'s own ATR(14) as a percent of price', sortValue: (r) => r.strength,
      render: (r) => (r.strength === null ? '—' : <span className={r.strength >= 0 ? 'pos' : 'neg'}>{r.strength >= 0 ? '+' : ''}{r.strength.toFixed(2)}</span>) },
    { key: 'zone', header: 'Zone now', render: (r) => (r.has_live_zone ? <Chip tone={tone}>Live zone</Chip> : '—') },
    { key: 'adtv', header: 'Turnover (₹cr)', align: 'right', sortValue: (r) => r.adtv_crore, render: (r) => (r.adtv_crore == null ? '—' : r.adtv_crore.toLocaleString('en-IN')) },
  ], [tone]);
  return (
    <div>
      <h4 className={tone === 'positive' ? 'pos' : 'neg'}>{tone === 'positive' ? '▲ Bullish' : '▼ Bearish'} <small className="ui-muted">{ranked.length} stocks</small></h4>
      <DataTable caption={tone === 'positive' ? 'Bullish strength' : 'Bearish strength'} columns={columns} rows={ranked} rowKey={(r) => r.instrument_id}
        virtualiseAbove={40} onRowClick={onSelectSymbol ? (r) => onSelectSymbol(r.symbol) : undefined}
        empty="No stock scores today - not enough daily history to compute a normal range." />
    </div>
  );
}

export function MarketStrength({ board, onSelectSymbol }: { board: StrengthBoard; onSelectSymbol?: (symbol: string) => void }) {
  return (
    <section className="zb-panel" aria-label="Market strength">
      <div className="zb-pulse-top">
        <div><span className="zb-lab">Market strength</span><small className="zb-rule">Ranks the whole universe, not just stocks with a live zone</small></div>
      </div>
      <div className="zb-grid">
        <List rows={board.bullish} tone="positive" onSelectSymbol={onSelectSymbol} />
        <List rows={board.bearish} tone="negative" onSelectSymbol={onSelectSymbol} />
      </div>
      {board.unscored > 0 && <p className="ui-muted">{board.unscored} stock{board.unscored === 1 ? '' : 's'} not scored yet - fewer than 15 stored daily bars to measure a normal range.</p>}
      <p className="zb-sub">{board.methodology}</p>
    </section>
  );
}

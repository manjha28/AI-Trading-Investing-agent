import { useCallback, useEffect, useState } from 'react';
import { apiRequest } from '../api';
import '../pages/zoneBoard/zoneBoard.css';

type Zone = {
  direction: 'bullish' | 'bearish'; lo: string; hi: string; status: string; impulse_time: string; zone_time: string;
  distance_pct: number | null; invalidation: string; atr: string | null; range_x_atr: number | null; volume_x: number | null;
  next_level: { price: string; kind: string } | null; reward_risk: number | null;
};
type Card = { symbol: string; last: string; vwap: string | null; turnover_usd: string; spread_bps: string; funding_rate: string | null; zones: Record<string, Zone> };
type Board = {
  label: string; built_at: string; universe_size: number; resolution: string; lookback_days: number;
  params: Record<string, number>; bullish: Card[]; bearish: Card[];
  coverage: { universe_size: number; shown: number; skipped: number }; skipped: { symbol: string; reason: string; detail: string }[];
};

const when = (iso: string) => new Intl.DateTimeFormat('en-GB', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false, timeZone: 'UTC' }).format(new Date(iso)) + ' UTC';
const money = (s: string) => `$${Number(s).toLocaleString('en-US', { maximumFractionDigits: 2 })}`;

function CoinCard({ card, dir }: { card: Card; dir: 'bullish' | 'bearish' }) {
  const z = card.zones[dir];
  const bull = dir === 'bullish';
  return (
    <div className={`zb-card`} style={{ cursor: 'default' }}>
      <div className="zb-ch">
        <span className="zb-av" aria-hidden="true">{card.symbol.slice(0, 2)}</span>
        <div style={{ minWidth: 0 }}>
          <div className="zb-nm">{card.symbol}</div>
          <div className="zb-pc">Turnover {money(card.turnover_usd)} · spread {card.spread_bps} bps</div>
        </div>
      </div>
      <div className="zb-info">
        <span>Zone {z.lo} – {z.hi}</span>
        <span>{z.status} · {z.distance_pct?.toFixed(2)}% away</span>
      </div>
      <div className="zb-info">
        <span>Last {card.last}{card.vwap ? ` · VWAP ${card.vwap}` : ''}</span>
        <span>Invalidation: {bull ? 'close below' : 'close above'} {z.invalidation}</span>
      </div>
      {z.range_x_atr != null && <div className="zb-info"><span>Impulse {z.range_x_atr}× ATR{z.volume_x != null ? ` · vol ${z.volume_x}×` : ''}</span><span>{z.reward_risk ? `R:R 1:${z.reward_risk}` : ''}</span></div>}
      <div className="zb-info"><span>Impulse: {when(z.impulse_time)}</span></div>
    </div>
  );
}

function Column({ dir, cards }: { dir: 'bullish' | 'bearish'; cards: Card[] }) {
  const bull = dir === 'bullish';
  return (
    <section className={`zb-side ${bull ? 'bull' : 'bear'}`}>
      <div className="zb-sidehead"><b>{bull ? 'Bullish zones' : 'Bearish zones'} · {cards.length}</b><small>{bull ? 'price above a fresh/tested support zone' : 'price below a fresh/tested supply zone'}</small></div>
      {cards.length === 0 ? <p className="zb-empty">No {dir} zone within the distance limit right now.</p> :
        <div className="zb-cards">{cards.map((c) => <CoinCard key={c.symbol} card={c} dir={dir} />)}</div>}
    </section>
  );
}

export function CryptoZoneBoardPage() {
  const [board, setBoard] = useState<Board | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const load = useCallback(async (quiet = false) => {
    if (!quiet) setLoading(true);
    try {
      const b = await apiRequest<Board>('/crypto-zone-board');
      setBoard(b);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'The crypto zone board could not be loaded.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);
  useEffect(() => {
    const id = window.setInterval(() => void load(true), 45_000);
    return () => window.clearInterval(id);
  }, [load]);

  return (
    <div className="zb">
      <div className="zb-head">
        <p className="eyebrow">Signals · crypto order-block zones (Delta, top {board?.universe_size ?? 20} by liquidity)</p>
        <div className="zb-badges">
          <span className="zb-badge">24/7 rolling window · {board?.resolution ?? '5m'} candles</span>
          <span className="zb-badge">Unvalidated for crypto: see label below</span>
        </div>
        <button type="button" className="secondary-button" onClick={() => void load()} disabled={loading}>{loading ? 'Loading…' : 'Refresh'}</button>
      </div>
      <p className="zb-sub">{board?.label ?? 'Decision support, not investment advice. Zones are context, not signals or orders.'}</p>
      {error && <p className="error-message" role="alert">{error}</p>}
      {loading && !board && <p className="table-empty" role="status">Fetching live Delta tickers and building zones for the current top-liquidity universe…</p>}
      {board && (
        <>
          <div className="zb-banner" role="status">Built {when(board.built_at)}. Universe re-selected by 24h turnover each refresh: {board.coverage.shown} of {board.coverage.universe_size} coins produced a usable zone board ({board.coverage.skipped} skipped - see below).</div>
          <div className="zb-grid">
            <div>
              <Column dir="bullish" cards={board.bullish} />
              <Column dir="bearish" cards={board.bearish} />
            </div>
          </div>
          {board.skipped.length > 0 && (
            <section className="zb-panel"><h3>Skipped <span>{board.skipped.length}</span></h3>
              <ul className="zb-hidden-list">{board.skipped.map((s) => <li key={s.symbol}><span className="zb-reason">{s.reason}</span><b>{s.symbol}</b> {s.detail}</li>)}</ul>
            </section>
          )}
          <section className="zb-panel">
            <h3>How this differs from the NSE Zone Board</h3>
            <p className="zb-sub">Same detection rule (impulse ≥ {board.params.impulse_atr}× ATR({board.params.atr_len}) breaking the prior {board.params.break_bars} candles; zone = body of the last opposite candle within {board.params.back_bars} candles before it), but no trading session: this is a rolling {board.lookback_days}-day window, refreshed continuously, on whichever 20 Delta perpetuals currently have the most 24h turnover - that set can change at any refresh. The thresholds above were only ever checked against NSE equity candles; they have not been separately tuned or backtested for crypto.</p>
          </section>
        </>
      )}
    </div>
  );
}

import { useCallback, useEffect, useMemo, useState } from 'react';
import { apiRequest } from '../api';
import { CryptoZoneChart } from './cryptoZoneBoard/CryptoZoneChart';
import type { Board, Card, Detail, FlowCard } from './cryptoZoneBoard/types';
import { groupIN, num } from './cryptoZoneBoard/types';
import './zoneBoard/zoneBoard.css';

type Dir = 'bullish' | 'bearish';
const SHOWN = 7;
const signed = (v: number | null | undefined) => (v == null ? '—' : `${v >= 0 ? '+' : ''}${v.toFixed(2)}%`);
const when = (iso: string) => new Intl.DateTimeFormat('en-GB', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false, timeZone: 'UTC' }).format(new Date(iso)) + ' UTC';

function MiniCard({ card, rank, dir, selected, onPick }: { card: Card; rank: number; dir: Dir; selected: boolean; onPick: () => void }) {
  const z = card.zones[dir];
  const passed = z.passed ?? 0;
  const distance = z.distance_pct == null ? '—' : `${z.distance_pct.toFixed(2)}% ${dir === 'bullish' ? 'above' : 'below'}`;
  return (
    <button type="button" className={`zb-card${rank === 1 ? ' first' : ''}`} aria-pressed={selected} onClick={onPick}>
      <div className="zb-ch">
        <span className="zb-av" aria-hidden="true">{card.symbol.slice(0, 2)}</span>
        <div style={{ minWidth: 0 }}>
          <div className="zb-nm">{card.symbol}</div>
          <div className={`zb-pc ${(card.change_24h_pct ?? 0) >= 0 ? 'pos' : 'neg'}`} title="24h change vs price 24h ago - the standard crypto convention, not a session open">{signed(card.change_24h_pct)}</div>
        </div>
        <span className="zb-rk">{String(rank).padStart(2, '0')}</span>
      </div>
      <div className="zb-dots" title={`${passed} of 5 zone checks pass`}>{Array.from({ length: 5 }, (_, i) => <i key={i} className={i < passed ? 'on' : ''} aria-hidden="true" />)}<span className="zb-dots-n">{passed}/5 checks</span></div>
      <div className="zb-info"><span>{distance}</span><span>{z.status} · ${Number(card.turnover_usd).toLocaleString('en-US', { maximumFractionDigits: 0 })} 24h turnover</span></div>
      {z.tradeable === false && z.tradeable_reasons && z.tradeable_reasons.length > 0 && (
        <div className="zb-chips"><span className="zb-chip" title="Hidden by default; shown because 'Show untradeable' is on">{z.tradeable_reasons[0]}</span></div>
      )}
      {rank === 1 && (
        <div className="zb-chips">
          <span className="zb-chip">Zone checks {passed}/5</span>
          <span className="zb-chip">Spread {card.spread_bps} bps</span>
          {card.funding_rate && <span className="zb-chip">Funding {card.funding_rate}</span>}
        </div>
      )}
    </button>
  );
}

function Column({ dir, cards, total, untradeableHidden, rankingRule, sel, onPick }: {
  dir: Dir; cards: Card[]; total: number; untradeableHidden: number; rankingRule: string;
  sel: { symbol: string; direction: Dir } | null; onPick: (c: Card) => void;
}) {
  const [all, setAll] = useState(false);
  const shown = all ? cards : cards.slice(0, SHOWN);
  const bull = dir === 'bullish';
  return (
    <section className={`zb-side ${bull ? 'bull' : 'bear'}`} aria-label={`${bull ? 'Bullish' : 'Bearish'} zones`}>
      <div className="zb-sidehead"><b>{bull ? 'Bullish zones' : 'Bearish zones'} · {total}</b>
        <span style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-end', gap: 2 }}>
          <small>{bull ? 'price above a fresh or tested support zone' : 'price below a fresh or tested supply zone'}</small>
          <small>{rankingRule}</small>
        </span>
      </div>
      {cards.length === 0 ? <p className="zb-empty">No fresh or tested {dir} zone within the distance limit right now.</p> : (
        <div className="zb-cards">{shown.map((c, i) => <MiniCard key={c.symbol} card={c} rank={i + 1} dir={dir} selected={sel?.symbol === c.symbol && sel.direction === dir} onPick={() => onPick(c)} />)}</div>
      )}
      {cards.length > SHOWN && <div className="zb-more"><button type="button" onClick={() => setAll((v) => !v)}>{all ? 'Show fewer' : `Show all ${cards.length}`}</button></div>}
      {untradeableHidden > 0 && <p className="zb-sub" style={{ fontSize: 11 }}>{untradeableHidden} more hidden by the tradeable filter - use "Show untradeable" above.</p>}
    </section>
  );
}

function FlowStrip({ title, cards }: { title: string; cards: FlowCard[] }) {
  if (cards.length === 0) return null;
  return (
    <div>
      <b style={{ fontSize: 12 }}>{title}</b>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 4 }}>
        {cards.map((c) => (
          <span key={c.symbol} className="zb-chip" title={`${c.symbol} 24h change`}>
            {c.symbol} <span style={{ color: (c.change_24h_pct ?? 0) >= 0 ? 'var(--positive)' : 'var(--negative)' }}>{signed(c.change_24h_pct)}</span>
          </span>
        ))}
      </div>
    </div>
  );
}

function DetailPanel({ detail, dir }: { detail: Detail; dir: Dir }) {
  const z = detail.zones?.[dir];
  const bull = dir === 'bullish';
  if (!detail.found || !z) return <section className="zb-detail"><p className="zb-empty">{detail.symbol} no longer has a live {dir} zone in the latest build.</p></section>;
  const sup = detail.levels?.support.map((x) => groupIN(x.price)).join(' · ') || '—';
  const res = detail.levels?.resistance.map((x) => groupIN(x.price)).join(' · ') || '—';
  const stats: [string, React.ReactNode][] = [
    ['Price', `$${groupIN(detail.last)}`], ['24h change', signed(detail.change_24h_pct)],
    ['Zone', `${groupIN(z.lo)} – ${groupIN(z.hi)}`],
    ['Status', <span key="s" className={`zb-status ${z.status}`}>{z.status}</span>], ['Checks', `${z.passed ?? 0} of 5`],
    ['VWAP', groupIN(detail.vwap)], [bull ? 'Support' : 'Resistance', bull ? sup : res], [bull ? 'Resistance' : 'Support', bull ? res : sup],
    ['R:R to next level (net of Delta fees)', z.reward_risk ? `1:${z.reward_risk}` : '—'],
  ];
  return (
    <section className={`zb-detail ${bull ? 'bull' : 'bear'}`} aria-label={`${detail.symbol} zone chart`}>
      <div className="zb-dtop">
        <span className="zb-av" aria-hidden="true">{detail.symbol.slice(0, 2)}</span>
        <div><h3>{detail.symbol}</h3><small>Delta perpetual · 24/7 rolling window</small></div>
      </div>
      <CryptoZoneChart detail={detail} direction={dir} />
      <div className="zb-legend"><span className="z">{bull ? 'Bullish' : 'Bearish'} zone</span><span className="k">Hollow candle = closed up, solid = closed down</span><span className="v">VWAP</span><span className="l">Support / resistance</span></div>
      <dl className="zb-stats">{stats.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>
      <p className="zb-note">Zone is context, not a signal: no entry, stop or target is an order. This mechanism was pre-registered and backtested on NSE equities with NO net edge after realistic costs; it has not been separately validated for crypto.</p>
    </section>
  );
}

export function CryptoZoneBoardPage() {
  const [showUntradeable, setShowUntradeable] = useState(false);
  const [board, setBoard] = useState<Board | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [sel, setSel] = useState<{ symbol: string; direction: Dir } | null>(null);
  const [detail, setDetail] = useState<Detail | null>(null);
  const [detailError, setDetailError] = useState<string | null>(null);

  const load = useCallback(async (quiet = false) => {
    if (!quiet) setLoading(true);
    try {
      const b = await apiRequest<Board>(`/crypto-zone-board?show_untradeable=${showUntradeable}`);
      setBoard(b); setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'The crypto zone board could not be loaded.');
    } finally {
      setLoading(false);
    }
  }, [showUntradeable]);

  useEffect(() => { void load(); }, [load]);
  useEffect(() => { const id = window.setInterval(() => void load(true), 45_000); return () => window.clearInterval(id); }, [load]);

  useEffect(() => {
    if (!board) return;
    const has = sel && (sel.direction === 'bullish' ? board.bullish : board.bearish).some((c) => c.symbol === sel.symbol);
    if (has) return;
    const first = board.bullish[0] ?? board.bearish[0];
    setSel(first ? { symbol: first.symbol, direction: board.bullish[0] ? 'bullish' : 'bearish' } : null);
  }, [board, sel]);

  useEffect(() => {
    if (!sel) { setDetail(null); return undefined; }
    let active = true;
    setDetailError(null);
    apiRequest<Detail>(`/crypto-zone-board/coins/${encodeURIComponent(sel.symbol)}`).then((d) => { if (active) setDetail(d); })
      .catch((e: unknown) => { if (active) { setDetail(null); setDetailError(e instanceof Error ? e.message : 'Could not load this coin.'); } });
    return () => { active = false; };
  }, [sel?.symbol, sel?.direction, board?.built_at]);

  const totalHidden = useMemo(() => (board ? board.bullish_untradeable_hidden + board.bearish_untradeable_hidden : 0), [board]);

  return (
    <div className="zb">
      <div className="zb-head">
        <p className="eyebrow">Signals · crypto order-block zones (Delta, top {board?.universe_size ?? 20} by 24h turnover)</p>
        <div className="zb-badges">
          <span className="zb-badge">24/7 rolling window · {board?.resolution ?? '5m'} candles, UTC</span>
          <span className="zb-badge">Unvalidated for crypto: see note below</span>
        </div>
        <div className="zb-tools">
          <button type="button" className="secondary-button" aria-pressed={showUntradeable} onClick={() => setShowUntradeable((v) => !v)}>
            {showUntradeable ? 'Hide untradeable' : `Show untradeable (${totalHidden})`}
          </button>
          <button type="button" className="secondary-button" onClick={() => void load()} disabled={loading}>{loading ? 'Loading…' : 'Refresh'}</button>
        </div>
      </div>
      <p className="zb-sub">{board?.label ?? 'Decision support, not investment advice. Zones are context, not signals or orders.'}</p>
      {error && <p className="error-message" role="alert">{error}</p>}
      {loading && !board && <p className="table-empty" role="status">Fetching live Delta tickers and building zones for the current top-liquidity universe…</p>}
      {board && (
        <>
          <div className="zb-banner" role="status">Built {when(board.built_at)}. {board.coverage.shown} of {board.coverage.universe_size} coins produced a usable zone board ({board.coverage.skipped} skipped).</div>
          {(board.leaders.length > 0 || board.laggards.length > 0) && (
            <section className="zb-panel" aria-label="24h flow">
              <h3>24h flow <span>leaders and laggards, vs price 24h ago</span></h3>
              <div style={{ display: 'flex', gap: 24, flexWrap: 'wrap' }}>
                <FlowStrip title="Leaders" cards={board.leaders} />
                <FlowStrip title="Laggards" cards={board.laggards} />
              </div>
            </section>
          )}
          <div className="zb-grid">
            <div>
              <Column dir="bullish" cards={board.bullish} total={board.bullish_total} untradeableHidden={board.bullish_untradeable_hidden} rankingRule={board.ranking_rule} sel={sel} onPick={(c) => setSel({ symbol: c.symbol, direction: 'bullish' })} />
              <Column dir="bearish" cards={board.bearish} total={board.bearish_total} untradeableHidden={board.bearish_untradeable_hidden} rankingRule={board.ranking_rule} sel={sel} onPick={(c) => setSel({ symbol: c.symbol, direction: 'bearish' })} />
            </div>
            <div className="zb-detail-wrap">
              {detailError ? <p className="error-message" role="alert">{detailError}</p> : detail && sel ? <DetailPanel detail={detail} dir={sel.direction} /> : <p className="zb-empty">{sel ? 'Loading the chart…' : 'Select a coin to see its zone chart.'}</p>}
            </div>
          </div>
          {board.skipped.length > 0 && (
            <section className="zb-panel"><h3>Skipped <span>{board.skipped.length}</span></h3>
              <ul className="zb-hidden-list">{board.skipped.map((s) => <li key={s.symbol}><span className="zb-reason">{s.reason}</span><b>{s.symbol}</b> {s.detail}</li>)}</ul>
            </section>
          )}
          <section className="zb-panel">
            <h3>How this differs from the NSE Zone Board</h3>
            <p className="zb-sub">Same detection rule (impulse ≥ {board.params.impulse_atr}× ATR({board.params.atr_len}) breaking the prior {board.params.break_bars} candles; zone = body of the last opposite candle within {board.params.back_bars} candles before it; ATR already adapts to each coin's own volatility, so the multiplier is the same one used for NSE equities, not weakened or tightened). But: no trading session (rolling {board.lookback_days}-day window, refreshed continuously); the universe is re-selected by 24h turnover every refresh; the tradeable filter uses a 24h USD turnover floor (${Number(board.params.min_turnover_usd).toLocaleString('en-US')}) instead of equity's average daily traded value, and no fixed price floor (crypto prices span sub-cent to six figures); R:R is net of Delta's own fee schedule ({board.params.round_trip_cost_pct}% round trip, not Dhan's).</p>
          </section>
        </>
      )}
    </div>
  );
}

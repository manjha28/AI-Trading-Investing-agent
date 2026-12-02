import { useCallback, useEffect, useMemo, useState } from 'react';
import { apiRequest } from '../api';
import { ZoneChart } from './zoneBoard/ZoneChart';
import { ZonePulse } from './zoneBoard/ZonePulse';
import { ZoneProfile } from './zoneBoard/ZoneProfile';
import type { Board, Card, Detail, Universe, Zone } from './zoneBoard/types';
import { deliveryText, deliveryVsAvg, groupIN, oiText, signed } from './zoneBoard/types';
import './zoneBoard/zoneBoard.css';

type Dir = 'bullish' | 'bearish';
const SHOWN = 7;
const REASONS: Record<string, string> = {
  behind: 'Older bars', stale: 'Stale', incomplete: 'Incomplete', partial_session: 'Partial session', thin_volume: 'Thin volume', too_early: 'Too early', no_candles: 'No candles',
};
const UNIVERSE_LABEL: Record<Universe, string> = { all: 'All tracked', fno: 'F&O', held: 'My holdings' };

const messageOf = (e: unknown) => (e instanceof Error && e.message ? e.message : 'The zone board could not be loaded.');
const when = (iso: string) => new Intl.DateTimeFormat('en-GB', { day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'Asia/Kolkata' }).format(new Date(iso));
const sessionLabel = (d: string | null) => (d ? new Intl.DateTimeFormat('en-GB', { day: '2-digit', month: 'short', year: 'numeric', timeZone: 'UTC' }).format(new Date(`${d}T00:00:00Z`)) : '—');

function MiniCard({ card, rank, dir, selected, onPick }: { card: Card; rank: number; dir: Dir; selected: boolean; onPick: () => void }) {
  const z = card.zone;
  const passed = z.passed ?? 0;
  const distance = z.inside || z.distance_pct === 0 ? 'inside zone' : `${(z.distance_pct ?? 0).toFixed(2)}% ${dir === 'bullish' ? 'above' : 'below'}`;
  return (
    <button type="button" className={`zb-card${rank === 1 ? ' first' : ''}`} aria-pressed={selected} onClick={onPick} aria-label={`${card.symbol}, ${dir} zone ${z.lo} to ${z.hi}, ${distance}, ${z.status}`}>
      <div className="zb-ch">
        <span className="zb-av" aria-hidden="true">{card.symbol.slice(0, 2)}</span>
        <div style={{ minWidth: 0 }}>
          <div className="zb-nm" title={card.name}>{card.symbol}</div>
          <div className={`zb-pc ${(card.change_pct ?? 0) >= 0 ? 'pos' : 'neg'}`}>{signed(card.change_pct)}</div>
        </div>
        <span className="zb-rk">{String(rank).padStart(2, '0')}</span>
      </div>
      <div className="zb-dots" title={`${passed} of 5 zone checks`} aria-hidden="true">{Array.from({ length: 5 }, (_, i) => <i key={i} className={i < passed ? 'on' : ''} />)}</div>
      <ZoneProfile card={card} big={rank === 1} />
      <div className="zb-info"><span>{distance}</span><span>{z.status} · {z.age_candles} candles old</span></div>
      {rank === 1 && (
        <div className="zb-chips">
          <span className="zb-chip">Zone checks {passed}/5</span>
          {card.fno && <span className="zb-chip">F&amp;O</span>}
          <span className="zb-chip" title="Delivery % from the NSE bhavcopy">Delivery {deliveryText(card.context?.delivery)}</span>
          {card.fno && <span className="zb-chip" title="Daily futures open interest, Dhan near-month series">OI {oiText(card.context?.oi)}</span>}
          {card.held && <span className="zb-chip">You hold this</span>}
          {card.sector && <span className="zb-chip">{card.sector}</span>}
        </div>
      )}
    </button>
  );
}

function Column({ dir, cards, total, sel, onPick }: { dir: Dir; cards: Card[]; total: number; sel: { symbol: string; direction: Dir } | null; onPick: (c: Card) => void }) {
  const [all, setAll] = useState(false);
  const shown = all ? cards : cards.slice(0, SHOWN);
  const bull = dir === 'bullish';
  return (
    <section className={`zb-side ${bull ? 'bull' : 'bear'}`} aria-label={`${bull ? 'Bullish' : 'Bearish'} zones`}>
      <div className="zb-sidehead"><b>{bull ? 'Bullish zones' : 'Bearish zones'} · {total}</b><small>{bull ? 'price above a fresh or tested support zone' : 'price below a fresh or tested supply zone'}</small></div>
      {cards.length === 0 ? <p className="zb-empty">No fresh or tested {dir} zone within the distance limit in this universe.</p> : (
        <div className="zb-cards">{shown.map((c, i) => <MiniCard key={c.symbol} card={c} rank={i + 1} dir={dir} selected={sel?.symbol === c.symbol && sel.direction === dir} onPick={() => onPick(c)} />)}</div>
      )}
      {cards.length > SHOWN && <div className="zb-more"><button type="button" onClick={() => setAll((v) => !v)}>{all ? 'Show fewer' : `Show all ${cards.length}`}</button></div>}
    </section>
  );
}

function Derivation({ z, detail }: { z: Zone; detail: Detail }) {
  const p = detail.params;
  const bull = z.direction === 'bullish';
  return (
    <div className="zb-derive">
      <h4>How this zone was computed</h4>
      <ol>
        <li>Impulse: the candle at {new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'Asia/Kolkata' }).format(new Date(z.impulse_time))} IST had a range of <code>{groupIN(z.impulse_range)}</code>, which is <code>{z.range_x_atr ?? '—'} × ATR({p.atr_len})</code> (ATR {groupIN(z.atr)}), and closed {bull ? 'above' : 'below'} the prior {p.break_bars}-candle {bull ? 'high' : 'low'} of <code>{groupIN(z.break_level)}</code>. A candle only counts as an impulse at {p.impulse_atr} × ATR or more.</li>
        <li>Zone: the body of the last {bull ? 'red' : 'green'} candle within {p.back_bars} candles before the impulse, <code>{groupIN(z.lo)} – {groupIN(z.hi)}</code>.</li>
        <li>Fresh, tested or mitigated is read from later completed candles only. A close {bull ? `below ${groupIN(z.lo)}` : `above ${groupIN(z.hi)}`} mitigates the zone.</li>
        <li>Support and resistance are confirmed swing points (two candles each side) and the session high and low, merged when within 0.25%. VWAP is volume-weighted from the open. The parameters are fixed in code and no model sets a level.</li>
      </ol>
      {z.checks && <ul className="zb-checks">{z.checks.map((c) => <li key={c.key} className={c.pass ? 'ok' : ''}><b>{c.pass === null ? '?' : c.pass ? '✓' : '–'}</b><span>{c.label}{c.pass === null ? ' (unknown: not enough data)' : ''}</span></li>)}</ul>}
    </div>
  );
}

function DetailPanel({ detail, dir, rank, total }: { detail: Detail; dir: Dir; rank: number | null; total: number }) {
  const z = detail.live_zones[dir];
  const bull = dir === 'bullish';
  const closes = detail.candles.map((c) => Number(c.c));
  const mn = Math.min(...closes), mx = Math.max(...closes);
  const spark = closes.map((v, i) => `${((i / Math.max(1, closes.length - 1)) * 148 + 1).toFixed(1)},${(32 - ((v - mn) / (mx - mn || 1)) * 30).toFixed(1)}`).join(' ');
  if (!z) return <section className="zb-detail"><p className="zb-empty">{detail.symbol} no longer has a live {dir} zone in the latest build.</p></section>;
  const sup = detail.levels.support.map((x) => groupIN(x.price)).join(' · ') || '—';
  const res = detail.levels.resistance.map((x) => groupIN(x.price)).join(' · ') || '—';
  const stats: [string, React.ReactNode][] = [
    ['Price', `${groupIN(detail.last)} INR`], ['Move from open', signed(detail.change_pct)], ['Rank', rank ? `#${rank} of ${total}` : '—'], ['Delivery %', deliveryVsAvg(detail.context?.delivery) ?? deliveryText(detail.context?.delivery)], ['Futures OI', detail.fno ? oiText(detail.context?.oi) : 'Not an F&O stock'], ['Zone checks', `${z.passed ?? 0} of 5`],
    ['VWAP', groupIN(detail.vwap_last)], ['Order-block zone', `${groupIN(z.lo)} – ${groupIN(z.hi)}`], [bull ? 'S1 · S2' : 'R1 · R2', bull ? sup : res], ['Distance', z.inside || z.distance_pct === 0 ? 'inside zone' : `${(z.distance_pct ?? 0).toFixed(2)}% ${bull ? 'above' : 'below'}`],
    [bull ? 'R1 · R2' : 'S1 · S2', bull ? res : sup], ['Next-level R:R (geometry)', z.reward_risk ? `1 : ${z.reward_risk}` : '—'], ['Rule', `WATCH · ${bull ? 'BULLISH' : 'BEARISH'}${rank ? ` #${rank}` : ''}`],
    ['Status', <span key="s" className={`zb-status ${z.status}`}>{z.status}</span>],
  ];
  return (
    <section className={`zb-detail ${bull ? 'bull' : 'bear'}`} aria-label={`${detail.symbol} zone chart`}>
      <div className="zb-dtop">
        <span className="zb-av" aria-hidden="true">{detail.symbol.slice(0, 2)}</span>
        <div><h3>{detail.symbol}</h3><small>{detail.name} · {detail.sector ?? 'Unclassified'} · {sessionLabel(detail.session_date)}</small></div>
        <svg className="zb-spark" viewBox="0 0 150 34" aria-hidden="true"><polyline fill="none" stroke={bull ? 'var(--positive)' : 'var(--negative)'} strokeWidth={1.6} points={spark} /></svg>
      </div>
      <dl className="zb-stats">{stats.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>
      <ZoneChart detail={detail} direction={dir} />
      <div className="zb-legend"><span className="z">{bull ? 'Bullish' : 'Bearish'} zone</span><span className="v">VWAP</span><span className="l">Support / resistance (swing levels)</span><span className="i">Invalidation</span></div>
      {detail.held && <p className="zb-hold"><strong>You hold this stock.</strong> It sits {z.inside || z.distance_pct === 0 ? 'inside' : `${(z.distance_pct ?? 0).toFixed(2)}% ${bull ? 'above' : 'below'}`} a {dir} zone. This is context, not an order.</p>}
      <p className="zb-note"><strong>{z.status[0].toUpperCase() + z.status.slice(1)}.</strong> {z.status === 'fresh' ? 'No later candle has traded into the zone.' : 'A later candle traded into the zone but no close went through it.'} A zone is context, not a signal: no entry, stop or target is drawn, and no hit rate is claimed until this rule has a measured record (100 or more resolved trades with a 95% interval above zero). {detail.state.feed === 'live' ? '' : `These are ${sessionLabel(detail.session_date)} session candles.`}</p>
      <Derivation z={z} detail={detail} />
    </section>
  );
}

export function ZoneBoardPage() {
  const [universe, setUniverse] = useState<Universe>('all');
  const [board, setBoard] = useState<Board | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [sel, setSel] = useState<{ symbol: string; direction: Dir } | null>(null);
  const [detail, setDetail] = useState<Detail | null>(null);
  const [detailError, setDetailError] = useState<string | null>(null);

  const load = useCallback(async (quiet = false) => {
    if (!quiet) setLoading(true);
    try {
      const b = await apiRequest<Board>(`/zone-board?universe=${universe}`);
      setBoard(b);
      setError(null);
    } catch (e) {
      setError(messageOf(e));
    } finally {
      setLoading(false);
    }
  }, [universe]);

  useEffect(() => { void load(); }, [load]);
  const live = board?.state.feed === 'live';
  useEffect(() => {
    if (!live) return undefined;
    const id = window.setInterval(() => { void load(true); }, 60_000);
    return () => window.clearInterval(id);
  }, [live, load]);

  useEffect(() => {
    if (!board) return;
    const has = sel && (sel.direction === 'bullish' ? board.bullish : board.bearish).some((c) => c.symbol === sel.symbol);
    if (has) return;
    const first = board.bullish[0] ?? board.bearish[0];
    setSel(first ? { symbol: first.symbol, direction: first.zone.direction } : null);
  }, [board, sel]);

  useEffect(() => {
    if (!sel) { setDetail(null); return undefined; }
    let active = true;
    setDetailError(null);
    apiRequest<Detail>(`/zone-board/stocks/${encodeURIComponent(sel.symbol)}`).then((d) => { if (active) setDetail(d); }).catch((e: unknown) => { if (active) { setDetail(null); setDetailError(messageOf(e)); } });
    return () => { active = false; };
  }, [sel?.symbol, sel?.direction, board?.built_at]); // eslint-disable-line react-hooks/exhaustive-deps

  const rank = useMemo(() => {
    if (!board || !sel) return null;
    const list = sel.direction === 'bullish' ? board.bullish : board.bearish;
    const i = list.findIndex((c) => c.symbol === sel.symbol);
    return i >= 0 ? i + 1 : null;
  }, [board, sel]);

  const feedBadge = board?.state.feed === 'live' ? 'live' : board?.state.feed === 'behind' ? 'behind' : '';
  return (
    <div className="zb">
      <div className="zb-head">
        <div><p className="eyebrow">SIGNALS · ORDER-BLOCK ZONES</p><h2>Zone board</h2></div>
        <div className="zb-badges">
          {board && <span className={`zb-badge ${feedBadge}`}><i />{board.state.feed === 'live' ? 'Live' : board.state.feed === 'behind' ? 'Feed behind' : board.state.feed === 'closed' ? 'Market closed' : 'No data'} · {sessionLabel(board.state.session_date)} · completed 5m candles only</span>}
          <span className="zb-badge">Unvalidated: no measured hit rate yet</span>
        </div>
        <div className="zb-tools">
          <div className="zb-seg" role="group" aria-label="Universe">
            {(['all', 'fno', 'held'] as Universe[]).map((u) => <button key={u} type="button" aria-pressed={universe === u} onClick={() => setUniverse(u)}>{UNIVERSE_LABEL[u]}{board ? ` (${board.universe.counts[u]})` : ''}</button>)}
          </div>
          <button type="button" className="secondary-button" onClick={() => void load()} disabled={loading}>{loading ? 'Loading…' : 'Refresh'}</button>
        </div>
      </div>
      <p className="zb-sub">Decision support, not investment advice. Zones are context, not signals or orders; hypothetical, never real portfolio P&amp;L.</p>
      {error && <p className="error-message" role="alert">{error}</p>}
      {loading && !board && <p className="table-empty" role="status">Reading the stored 1-minute bars and building the zones. The first load can take several seconds.</p>}
      {board && (
        <>
          <div className={`zb-banner${board.state.feed === 'behind' ? ' warn' : ''}`} role="status">{board.state.note} Built {when(board.built_at)} IST.</div>
          {board.state.feed === 'none' ? <p className="table-empty">No stored 1-minute bars were found, so there is nothing to show. Nothing is estimated.</p> : (
            <>
              <ZonePulse pulse={board.pulse} paths={board.paths} grid={board.grid} />
              <div className="zb-grid">
                <div>
                  <Column dir="bullish" cards={board.bullish} total={board.bullish_total} sel={sel} onPick={(c) => setSel({ symbol: c.symbol, direction: 'bullish' })} />
                  <Column dir="bearish" cards={board.bearish} total={board.bearish_total} sel={sel} onPick={(c) => setSel({ symbol: c.symbol, direction: 'bearish' })} />
                </div>
                <div className="zb-detail-wrap">
                  {detailError ? <p className="error-message" role="alert">{detailError}</p> : detail && sel ? <DetailPanel detail={detail} dir={sel.direction} rank={rank} total={sel.direction === 'bullish' ? board.bullish_total : board.bearish_total} /> : <p className="zb-empty">{sel ? 'Loading the chart…' : 'Select a stock to see its zone chart.'}</p>}
                </div>
              </div>
              <section className="zb-panel" aria-label="Hidden by data checks">
                <h3>Hidden by data checks <span>{board.hidden.total} of {board.coverage.stocks_shown + board.coverage.stocks_hidden} tracked stocks</span></h3>
                <ul className="zb-hidden-list">
                  <li>{Object.entries(board.hidden.by_reason).map(([k, n]) => <span key={k}><span className="zb-reason">{REASONS[k] ?? k}</span> {n}{'  '}</span>)}{board.hidden.total === 0 && <span>Every tracked stock passed the checks.</span>}</li>
                  {board.hidden.examples.map((h) => <li key={h.symbol}><span className="zb-reason">{REASONS[h.reason] ?? h.reason}</span><b>{h.symbol}</b>{h.detail}</li>)}
                </ul>
              </section>
              <section className="zb-panel" aria-label="Data behind the board">
                <h3>Data behind the board <span>what is used, and what is not</span></h3>
                <div className="zb-table-wrap"><table className="zb-table">
                  <thead><tr><th>Input</th><th>How it is used</th></tr></thead>
                  <tbody>
                    <tr><td>Prices</td><td>Stored Dhan 1-minute bars, non-synthetic only. 5-minute candles are built from them; a candle that has not finished is never used. Each stock must pass the bar-quality check (at most 5% of minutes missing).</td></tr>
                    <tr><td>Freshness</td><td>{board.state.feed === 'live' ? `Live session: a stock whose last bar is older than ${board.params.stale_minutes} minutes is hidden.` : 'Outside the live session the board shows the last completed session and says so. Today\'s bars are loaded after the close.'}</td></tr>
                    <tr><td>Zone rule</td><td>Impulse of at least {board.params.impulse_atr} × ATR({board.params.atr_len}) closing beyond the prior {board.params.break_bars} candles; the zone is the body of the last opposite candle within {board.params.back_bars} candles before it. Zones further than {board.params.max_distance_pct}% from the last close are not listed.</td></tr>
                    <tr><td>Volume at price</td><td>{board.coverage.volume_note} Stocks with more than {Math.round(board.params.thin_zero_share * 100)}% zero-volume 5-minute candles are hidden as thin.</td></tr>
                    <tr><td>Universe</td><td>{board.universe.note} Sector is a coarse classification and is known for {board.coverage.sector_known_share === null ? '—' : `${Math.round(board.coverage.sector_known_share * 100)}%`} of the stocks shown; the rest are "Unclassified".</td></tr>
                    <tr><td>Delivery %</td><td>NSE full bhavcopy, published after the close. Latest stored session: {board.coverage.delivery_latest ? sessionLabel(board.coverage.delivery_latest) : '—'}. Shown as a dash when the board session has none; an older figure is dated, never passed off as current.</td></tr>
                    <tr><td>Futures open interest</td><td>Dhan daily futures candles (near-month series), topped up nightly. Latest stored day: {board.coverage.oi_latest ? sessionLabel(board.coverage.oi_latest) : '—'}. The one-day change is hidden when it is large enough to be a contract roll.</td></tr>
                    <tr><td>Not included yet</td><td>A live refresh during the session. Nothing is estimated.</td></tr>
                  </tbody>
                </table></div>
              </section>
            </>
          )}
        </>
      )}
    </div>
  );
}

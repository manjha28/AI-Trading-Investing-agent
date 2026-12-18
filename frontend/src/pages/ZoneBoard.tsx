import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { apiRequest } from '../api';
import { ZoneLiveChart } from './zoneBoard/ZoneLiveChart';
import { SignalPanel } from './zoneBoard/SignalRadarChart';
import { Leaders, OrderFlow } from './zoneBoard/OrderFlowChart';
import { ZoneProfile } from './zoneBoard/ZoneProfile';
import type { Board, Book, BookLevel, Card, Depth, Detail, Signals, Universe, Zone } from './zoneBoard/types';
import { deliveryText, deliveryVsAvg, fetchLine, groupIN, num, oiText, oiUsable, reducedMotion, signed } from './zoneBoard/types';
import type { Live } from './zoneBoard/types';
import './zoneBoard/zoneBoard.css';

type Dir = 'bullish' | 'bearish';
const SHOWN = 7;
const SHOWN_PAGE = 20;   // matches the backend's ZoneConfig.top_n page size
const REASONS: Record<string, string> = {
  behind: 'Older bars', stale: 'Stale', incomplete: 'Incomplete', partial_session: 'Partial session', thin_volume: 'Thin volume', too_early: 'Too early', no_candles: 'No candles',
};
const UNIVERSE_LABEL: Record<Universe, string> = { all: 'All tracked', fno: 'F&O', held: 'My holdings' };

const messageOf = (e: unknown) => (e instanceof Error && e.message ? e.message : 'The zone board could not be loaded.');
const when = (iso: string) => new Intl.DateTimeFormat('en-GB', { day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'Asia/Kolkata' }).format(new Date(iso));
const sessionLabel = (d: string | null) => (d ? new Intl.DateTimeFormat('en-GB', { day: '2-digit', month: 'short', year: 'numeric', timeZone: 'UTC' }).format(new Date(`${d}T00:00:00Z`)) : '—');
const candleMinutes = (candle?: string) => Number(/^(\d+)/.exec(candle ?? '')?.[1] ?? 5);
/** "zone formed 6 candles (30m) ago" / "... (2.5h) ago" - the same wording for every status, so "tested" never just says a bare candle count. */
const ageText = (ageCandles: number, mins: number) => {
  const totalMin = ageCandles * mins;
  const hours = totalMin / 60;
  const span = hours >= 1 ? `${Number(hours.toFixed(1))}h` : `${totalMin}m`;
  return `zone formed ${ageCandles} candle${ageCandles === 1 ? '' : 's'} (${span}) ago`;
};

function MiniCard({ card, rank, dir, selected, session, candleMins, onPick }: { card: Card; rank: number; dir: Dir; selected: boolean; session: string | null; candleMins: number; onPick: () => void }) {
  const z = card.zone;
  const passed = z.passed ?? 0;
  const distance = z.inside || z.distance_pct === 0 ? 'inside zone' : `${(z.distance_pct ?? 0).toFixed(2)}% ${dir === 'bullish' ? 'above' : 'below'}`;
  return (
    <button type="button" className={`zb-card${rank === 1 ? ' first' : ''}`} aria-pressed={selected} onClick={onPick} aria-label={`${card.symbol}, ${dir} zone ${z.lo} to ${z.hi}, ${distance}, ${z.status}`}>
      <div className="zb-ch">
        <span className="zb-av" aria-hidden="true">{card.symbol.slice(0, 2)}</span>
        <div style={{ minWidth: 0 }}>
          <div className="zb-nm" title={card.name}>{card.symbol}</div>
          <div className={`zb-pc ${(card.change_pct ?? 0) >= 0 ? 'pos' : 'neg'}`} title={`From the day's open. ${card.day_change_pct !== null && card.day_change_pct !== undefined ? `Day change vs previous close: ${signed(card.day_change_pct)}` : 'Previous close unknown.'}`}>{signed(card.change_pct)}</div>
        </div>
        <span className="zb-rk">{String(rank).padStart(2, '0')}</span>
      </div>
      <div className="zb-dots" title={`${passed} of 5 zone checks pass`}>{Array.from({ length: 5 }, (_, i) => <i key={i} className={i < passed ? 'on' : ''} aria-hidden="true" />)}<span className="zb-dots-n">{passed}/5 checks</span></div>
      <ZoneProfile card={card} big={rank === 1} />
      <div className="zb-info"><span>{distance}</span><span>{z.status} · {ageText(z.age_candles, candleMins)}</span></div>
      {z.tradeable === false && z.tradeable_reasons && z.tradeable_reasons.length > 0 && (
        <div className="zb-chips"><span className="zb-chip" title="Hidden by default; shown because 'Show untradeable' is on">{z.tradeable_reasons[0]}</span></div>
      )}
      {rank === 1 && (
        <div className="zb-chips">
          <span className="zb-chip">Zone checks {passed}/5</span>
          {card.fno && <span className="zb-chip">F&amp;O</span>}
          <span className="zb-chip" title="Delivery % from the NSE bhavcopy">Delivery {deliveryText(card.context?.delivery)}</span>
          {card.fno && oiUsable(card.context?.oi, session) && <span className="zb-chip" title="Daily futures open interest, Dhan near-month series">OI {oiText(card.context?.oi)}</span>}
          {card.held && <span className="zb-chip">You hold this</span>}
          {card.sector && <span className="zb-chip">{card.sector}</span>}
        </div>
      )}
    </button>
  );
}

function Column({ dir, cards, total, offset, sel, session, rankingRule, candleMins, onPick, onShowNext }: {
  dir: Dir; cards: Card[]; total: number; offset: number; session: string | null; rankingRule?: string; candleMins: number;
  sel: { symbol: string; direction: Dir } | null; onPick: (c: Card) => void; onShowNext: () => void;
}) {
  const [all, setAll] = useState(false);
  const shown = all ? cards : cards.slice(0, SHOWN);
  const bull = dir === 'bullish';
  const hasMore = offset + cards.length < total;
  return (
    <section className={`zb-side ${bull ? 'bull' : 'bear'}`} aria-label={`${bull ? 'Bullish' : 'Bearish'} zones`}>
      <div className="zb-sidehead"><b>{bull ? 'Bullish zones' : 'Bearish zones'} · {total}</b>
        <span style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-end', gap: 2 }}>
          <small>{bull ? 'price above a fresh or tested support zone' : 'price below a fresh or tested supply zone'}</small>
          {rankingRule && <small>{rankingRule}</small>}
        </span>
      </div>
      {cards.length === 0 ? <p className="zb-empty">No fresh or tested {dir} zone within the distance limit in this universe.</p> : (
        <div className="zb-cards">{shown.map((c, i) => <MiniCard key={c.symbol} card={c} rank={offset + i + 1} dir={dir} session={session} candleMins={candleMins} selected={sel?.symbol === c.symbol && sel.direction === dir} onPick={() => onPick(c)} />)}</div>
      )}
      {cards.length > SHOWN && <div className="zb-more"><button type="button" onClick={() => setAll((v) => !v)}>{all ? 'Show fewer' : `Show top ${offset + cards.length} of ${total}`}</button></div>}
      {all && hasMore && <div className="zb-more"><button type="button" onClick={onShowNext}>Show next {Math.min(SHOWN_PAGE, total - offset - cards.length)}</button></div>}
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

/** C1: a hypothetical reference built only from this zone's own stored numbers (stop mirrors the backend's realistic_reward_risk
 * margin of 0.1 x ATR beyond the zone edge; R:R is the same net-of-costs figure already shown in the stats list) - never an order. */
function TradePlan({ z, detail, bull }: { z: Zone; detail: Detail; bull: boolean }) {
  const atr = z.atr ? num(z.atr) : null;
  const entry = num(detail.last);
  const stop = atr !== null ? (bull ? num(z.lo) - 0.1 * atr : num(z.hi) + 0.1 * atr) : null;
  const risk = stop !== null && !Number.isNaN(entry) ? Math.abs(entry - stop) : null;
  return (
    <div className="zb-plan" aria-label="Hypothetical trade plan for this zone">
      <h4>Trade plan <small>hypothetical, not an order</small></h4>
      <dl>
        <div><dt>Entry</dt><dd>{groupIN(detail.last)}</dd></div>
        <div><dt>Stop</dt><dd>{stop !== null ? stop.toFixed(2) : '—'}</dd></div>
        <div><dt>Target</dt><dd>{z.next_level ? `${groupIN(z.next_level.price)}` : '—'}</dd></div>
        <div><dt>Risk / share</dt><dd>{risk !== null ? risk.toFixed(2) : '—'}</dd></div>
        <div><dt>R:R net of costs</dt><dd>{z.reward_risk ? `1:${z.reward_risk}` : '—'}</dd></div>
      </dl>
      {!z.next_level && <p className="zb-plan-note">No further level is stored beyond this zone, so no target or R:R can be shown.</p>}
    </div>
  );
}

const qtyIN = (n: number | null | undefined) => (n === null || n === undefined ? '—' : n.toLocaleString('en-IN'));
const clock = (iso: string) => new Date(iso).toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Kolkata' });
function bidAskText(d: Depth | null | undefined): string {
  if (!d) return '—';
  const side = (p: string | null, q: number | null) => (p === null ? '—' : `${groupIN(p)} × ${qtyIN(q)}`);
  const spread = d.spread_pct === null ? '' : ` · spread ${d.spread_pct.toFixed(2)}%`;
  return `${side(d.bid, d.bid_qty)} / ${side(d.ask, d.ask_qty)}${spread}${d.current ? '' : ` (as of ${clock(d.captured_at)})`}`;
}
function priceText(last: string, lv: Live | null | undefined): string {
  if (lv?.current && lv.last_price) return `${groupIN(lv.last_price)} INR · live, last trade ${clock(lv.last_trade_at)}`;
  return `${groupIN(last)} INR · last 1-minute candle`;
}
function dayVolumeText(lv: Live | null | undefined): string {
  if (!lv || lv.day_volume === null) return '—';
  return `${qtyIN(lv.day_volume)} shares${lv.current ? '' : ` (as of ${clock(lv.received_at)})`}`;
}
function bookText(d: Depth | null | undefined): string {
  if (!d || d.total_buy_qty === null || d.total_sell_qty === null) return '—';
  const share = d.buy_share === null ? '' : ` · ${Math.round(d.buy_share * 100)}% buy`;
  return `${qtyIN(d.total_buy_qty)} buy vs ${qtyIN(d.total_sell_qty)} sell${share}${d.current ? '' : ` (as of ${clock(d.captured_at)})`}`;
}

function BookLadder({ levels }: { levels: BookLevel[] }) {
  const max = Math.max(1, ...levels.flatMap((l) => [l.bid_qty ?? 0, l.ask_qty ?? 0]));
  return (
    <table className="zb-ladder" aria-label="Five best bid and ask levels">
      <thead><tr><th>Orders</th><th>Bid qty</th><th>Bid</th><th>Ask</th><th>Ask qty</th><th>Orders</th></tr></thead>
      <tbody>{levels.map((l, i) => (
        <tr key={i}>
          <td>{qtyIN(l.bid_orders)}</td>
          <td className="zb-lq bid" style={{ '--w': `${Math.round(((l.bid_qty ?? 0) / max) * 100)}%` } as React.CSSProperties}>{qtyIN(l.bid_qty)}</td>
          <td className="bid">{l.bid === null ? '—' : groupIN(l.bid)}</td>
          <td className="ask">{l.ask === null ? '—' : groupIN(l.ask)}</td>
          <td className="zb-lq ask" style={{ '--w': `${Math.round(((l.ask_qty ?? 0) / max) * 100)}%` } as React.CSSProperties}>{qtyIN(l.ask_qty)}</td>
          <td>{qtyIN(l.ask_orders)}</td>
        </tr>))}</tbody>
    </table>
  );
}

function DetailPanel({ detail, dir, rank, total, onOpen, signals, signalsError, builtAt, book }: { detail: Detail; dir: Dir; rank: number | null; total: number; onOpen?: (instrumentId: string) => void; signals: Signals | null; signalsError: string | null; builtAt?: string; book?: Book | null }) {
  const z = detail.live_zones[dir];
  const bull = dir === 'bullish';
  if (!z) return <section className="zb-detail"><p className="zb-empty">{detail.symbol} no longer has a live {dir} zone in the latest build.</p></section>;
  const sup = detail.levels.support.map((x) => groupIN(x.price)).join(' · ') || '—';
  const res = detail.levels.resistance.map((x) => groupIN(x.price)).join(' · ') || '—';
  const session = detail.state.session_date;
  const oi = detail.context?.oi;
  const oiShown = !detail.fno ? 'Not an F&O stock' : oiUsable(oi, session) ? oiText(oi) : oi ? `— (last stored ${oiText(oi).split(' · ').pop()})` : '—';
  const depth = book?.symbol === detail.symbol && book.depth ? book.depth : detail.context?.depth;      // the once-a-second read wins over the panel's first load
  const liveQ = book?.symbol === detail.symbol && book.live ? book.live : detail.context?.live;
  const where = z.inside || z.distance_pct === 0 ? 'inside zone' : `${(z.distance_pct ?? 0).toFixed(2)}% ${bull ? 'above' : 'below'}`;
  const stats: [string, React.ReactNode][] = [
    ['Price', priceText(detail.last, liveQ)], ['Day volume', dayVolumeText(liveQ)],
    ['Day', detail.day_change_pct != null ? `${signed(detail.day_change_pct)} (vs prev close ${groupIN(detail.prev_close)})` : 'Previous close unknown'],
    ['From open', signed(detail.change_pct)],
    ['Zone', `${groupIN(z.lo)} – ${groupIN(z.hi)}`], ['Distance', where],
    ['Status', <span key="s" className={`zb-status ${z.status}`}>{z.status}</span>], ['Checks', `${z.passed ?? 0} of 5`],
    ['VWAP', groupIN(detail.vwap_last)], ['Rank', rank ? `#${rank} of ${total}` : '—'],
    [bull ? 'Support' : 'Resistance', bull ? sup : res], [bull ? 'Resistance' : 'Support', bull ? res : sup],
    ['Delivery', deliveryVsAvg(detail.context?.delivery) ?? deliveryText(detail.context?.delivery)], ['Futures OI', oiShown],
    ['Bid / ask', bidAskText(depth)], ['Order book', bookText(depth)],
    ['R:R to next level', z.reward_risk ? `1:${z.reward_risk}` : '—'], ['Rule', `Watch · ${bull ? 'bullish' : 'bearish'}`],
  ];
  return (
    <section className={`zb-detail ${bull ? 'bull' : 'bear'}`} aria-label={`${detail.symbol} zone chart`}>
      <div className="zb-dtop">
        <span className="zb-av" aria-hidden="true">{detail.symbol.slice(0, 2)}</span>
        <div><h3>{detail.symbol}</h3><small>{detail.name} · {detail.sector ?? 'Unclassified'} · {sessionLabel(detail.session_date)}</small></div>
        {onOpen && detail.instrument_id && <button type="button" className="secondary-button zb-open" onClick={() => onOpen(detail.instrument_id as string)}>Open stock page</button>}
      </div>
      <ZoneLiveChart detail={detail} direction={dir} signals={signals} builtAt={builtAt} live={detail.state.feed === 'live'} />
      <dl className="zb-stats">{stats.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>
      {depth?.levels && depth.current && <BookLadder levels={depth.levels} />}
      {signalsError ? <p className="zb-empty">The signal radar could not be loaded: {signalsError}</p> : signals ? <SignalPanel signals={signals} symbol={detail.symbol} last={detail.last} /> : <p className="zb-empty">Loading the signal radar…</p>}
      <TradePlan z={z} detail={detail} bull={bull} />
      {detail.held && <p className="zb-hold"><strong>You hold this stock.</strong> It sits {z.inside || z.distance_pct === 0 ? 'inside' : `${(z.distance_pct ?? 0).toFixed(2)}% ${bull ? 'above' : 'below'}`} a {dir} zone. This is context, not an order.</p>}
      <p className="zb-note"><strong>{z.status[0].toUpperCase() + z.status.slice(1)}.</strong> {z.status === 'fresh' ? 'No later candle has traded into the zone.' : 'A later candle traded into the zone but no close went through it.'} A zone is context, not a signal: the plan above is a hypothetical reference built from this zone's own numbers, not an order, and no hit rate is claimed until this rule has a measured record (100 or more resolved trades with a 95% interval above zero). {detail.state.feed === 'live' ? '' : `These are ${sessionLabel(detail.session_date)} session candles.`}</p>
      <Derivation z={z} detail={detail} />
    </section>
  );
}

const EXPLAINER_KEY = 'zone-board-explainer-closed';
function Explainer() {
  const [open, setOpen] = useState(() => { try { return window.localStorage.getItem(EXPLAINER_KEY) !== '1'; } catch { return true; } });
  if (!open) return null;
  const close = () => { setOpen(false); try { window.localStorage.setItem(EXPLAINER_KEY, '1'); } catch { /* a blocked store only means the note shows again next visit */ } };
  return (
    <aside className="zb-explain" aria-label="How to read the zone board">
      <p><strong>How to read this.</strong> A zone is a price area where a strong move began. Bullish zones sit below the price and may act as support; bearish zones sit above it and may act as resistance. The five dots count how many of five checks a zone passes. It is context for your own decision, not a signal or an order.</p>
      <button type="button" className="secondary-button" onClick={close}>Got it</button>
    </aside>
  );
}

export type ZoneBoardState = { universe: Universe; showUntradeable: boolean; sel: { symbol: string; direction: Dir } | null };

export function ZoneBoardPage({ onOpenInstrument, initialState }: {
  onOpenInstrument?: (instrumentId: string, boardState: ZoneBoardState) => void;
  initialState?: ZoneBoardState | null;
} = {}) {
  const [universe, setUniverse] = useState<Universe>(initialState?.universe ?? 'all');
  const [showUntradeable, setShowUntradeable] = useState(initialState?.showUntradeable ?? false);
  const [board, setBoard] = useState<Board | null>(null);
  const [bullMore, setBullMore] = useState<Card[]>([]);
  const [bearMore, setBearMore] = useState<Card[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [sel, setSel] = useState<{ symbol: string; direction: Dir } | null>(initialState?.sel ?? null);
  const [detail, setDetail] = useState<Detail | null>(null);
  const [detailError, setDetailError] = useState<string | null>(null);
  const detailRef = useRef<HTMLDivElement | null>(null);
  const [signals, setSignals] = useState<Signals | null>(null);
  const [signalsError, setSignalsError] = useState<string | null>(null);
  const [book, setBook] = useState<Book | null>(null);

  /** A leader or an order flow tile opens that stock and brings its chart into view, since the chart sits further down the page. */
  const pickAndShow = useCallback((c: Card, direction: Dir) => {
    setSel({ symbol: c.symbol, direction });
    detailRef.current?.scrollIntoView?.({ behavior: reducedMotion() ? 'auto' : 'smooth', block: 'start' });
  }, []);

  const load = useCallback(async (quiet = false) => {
    if (!quiet) setLoading(true);
    try {
      const b = await apiRequest<Board>(`/zone-board?universe=${universe}&show_untradeable=${showUntradeable}`);
      setBoard(b);
      setBullMore([]); setBearMore([]);   // a fresh load (universe/toggle change or refresh) resets any extra pages
      setError(null);
    } catch (e) {
      setError(messageOf(e));
    } finally {
      setLoading(false);
    }
  }, [universe, showUntradeable]);

  const showNext = useCallback(async (dir: Dir) => {
    if (!board) return;
    const offset = dir === 'bullish' ? board.bullish.length + bullMore.length : board.bearish.length + bearMore.length;
    const param = dir === 'bullish' ? 'bullish_offset' : 'bearish_offset';
    try {
      const b = await apiRequest<Board>(`/zone-board?universe=${universe}&show_untradeable=${showUntradeable}&${param}=${offset}`);
      if (dir === 'bullish') setBullMore((prev) => [...prev, ...b.bullish]);
      else setBearMore((prev) => [...prev, ...b.bearish]);
    } catch (e) {
      setError(messageOf(e));
    }
  }, [board, bullMore, bearMore, universe, showUntradeable]);

  useEffect(() => { void load(); }, [load]);
  const live = board?.state.feed === 'live';
  useEffect(() => {
    if (!live) return undefined;
    const id = window.setInterval(() => { void load(true); }, 15_000);      // prices come from the live feed socket, so a short poll shows them within seconds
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

  useEffect(() => {
    if (!sel) { setSignals(null); return undefined; }
    let active = true;
    setSignalsError(null);
    apiRequest<Signals>(`/zone-board/stocks/${encodeURIComponent(sel.symbol)}/signals`).then((s) => { if (active) setSignals(s); }).catch((e: unknown) => { if (active) { setSignals(null); setSignalsError(messageOf(e)); } });
    return () => { active = false; };
  }, [sel?.symbol, board?.built_at]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { setSignals(null); }, [sel?.symbol]);

  /** While the market is live, the open stock's bid/ask, book and last price are read every second (the feed socket writes them every second; this read
   * touches only two stored rows and spends no Dhan request). */
  useEffect(() => {
    setBook(null);
    if (!sel || !live) return undefined;
    let active = true;
    let busy = false;
    const read = () => {
      if (busy) return;
      busy = true;
      apiRequest<Book>(`/zone-board/stocks/${encodeURIComponent(sel.symbol)}/book`).then((b) => { if (active) setBook(b); }).catch(() => { /* a missed read keeps the last one; the next second tries again */ }).finally(() => { busy = false; });
    };
    read();
    const id = window.setInterval(read, 1_000);
    return () => { active = false; window.clearInterval(id); };
  }, [sel?.symbol, live]); // eslint-disable-line react-hooks/exhaustive-deps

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
        <p className="eyebrow">Signals · order-block zones</p>
        <div className="zb-badges">
          {board && <span className={`zb-badge ${feedBadge}`}><i />{board.state.feed === 'live' ? 'Live' : board.state.feed === 'behind' ? 'Feed behind' : board.state.feed === 'closed' ? 'Market closed' : 'No data'} · {sessionLabel(board.state.session_date)} · 5m candles</span>}
          <span className="zb-badge">Unvalidated: no measured hit rate yet</span>
        </div>
        <div className="zb-tools">
          <div className="zb-seg" role="group" aria-label="Universe">
            {(['all', 'fno', 'held'] as Universe[]).map((u) => <button key={u} type="button" aria-pressed={universe === u} onClick={() => setUniverse(u)}>{UNIVERSE_LABEL[u]}{board ? ` (${board.universe.counts[u]})` : ''}</button>)}
          </div>
          <button type="button" className="secondary-button" aria-pressed={showUntradeable} onClick={() => setShowUntradeable((v) => !v)}>
            {showUntradeable ? 'Hide untradeable' : `Show untradeable (${(board?.bullish_untradeable_hidden ?? 0) + (board?.bearish_untradeable_hidden ?? 0)})`}
          </button>
          <button type="button" className="secondary-button" onClick={() => void load()} disabled={loading}>{loading ? 'Loading…' : 'Refresh'}</button>
        </div>
      </div>
      <p className="zb-sub">Decision support, not investment advice. Zones are context, not signals or orders; hypothetical, never real portfolio P&amp;L.</p>
      {error && <p className="error-message" role="alert">{error}</p>}
      {loading && !board && <p className="table-empty" role="status">Reading the stored 1-minute bars and building the zones. The first load can take several seconds.</p>}
      {board && (
        <>
          <div className={`zb-banner${board.state.feed === 'behind' ? ' warn' : ''}`} role="status">{board.state.feed === 'behind' && <strong>Not live. </strong>}{board.state.note} Built {when(board.built_at)} IST.{board.state.feed === 'behind' && <> {fetchLine(board.state.fetch)}</>}</div>
          <Explainer />
          {board.state.feed === 'none' ? <p className="table-empty">No stored 1-minute bars were found, so there is nothing to show. Nothing is estimated.</p> : (
            <>
              {board.pulse.total === 0 ? (
                <section className="zb-panel" aria-label="Order flow"><p className="zb-empty">{universe === 'held'
                  ? board.universe.held_total === 0 ? 'You hold no open positions, so there is nothing to show here.' : 'Your held stocks did not pass the zone board\'s data checks (see "Hidden by data checks" below).'
                  : 'No stock in this universe passed the data checks.'}</p></section>
              ) : (
                <>
                  <Leaders board={board} bull={board.bullish} bear={board.bearish} session={board.state.session_date} selected={sel?.symbol ?? null} onPick={pickAndShow} />
                  <OrderFlow board={board} bull={board.bullish} bear={board.bearish} session={board.state.session_date} selected={sel?.symbol ?? null} onPick={pickAndShow} />
                </>
              )}
              <div className={`zb-grid${board.state.feed === 'behind' ? ' zb-dim' : ''}`}>
                <div>
                  <Column dir="bullish" cards={[...board.bullish, ...bullMore]} total={board.bullish_total} offset={0} session={board.state.session_date} rankingRule={board.params.ranking_rule} candleMins={candleMinutes(board.params.candle)} sel={sel} onPick={(c) => setSel({ symbol: c.symbol, direction: 'bullish' })} onShowNext={() => void showNext('bullish')} />
                  <Column dir="bearish" cards={[...board.bearish, ...bearMore]} total={board.bearish_total} offset={0} session={board.state.session_date} rankingRule={board.params.ranking_rule} candleMins={candleMinutes(board.params.candle)} sel={sel} onPick={(c) => setSel({ symbol: c.symbol, direction: 'bearish' })} onShowNext={() => void showNext('bearish')} />
                </div>
                <div className="zb-detail-wrap" ref={detailRef}>
                  {detailError ? <p className="error-message" role="alert">{detailError}</p> : detail && sel ? <DetailPanel onOpen={onOpenInstrument && ((id) => onOpenInstrument(id, { universe, showUntradeable, sel }))} detail={detail} dir={sel.direction} rank={rank} signals={signals && signals.symbol === detail.symbol ? signals : null} signalsError={signalsError} builtAt={board.built_at} book={book} total={sel.direction === 'bullish' ? board.bullish_total : board.bearish_total} /> : <p className="zb-empty">{sel ? 'Loading the chart…' : 'Select a stock to see its zone chart.'}</p>}
                </div>
              </div>
              <section className="zb-panel" aria-label="Hidden by data checks">
                <h3>Hidden by data checks <span>{board.hidden.total} of {board.coverage.stocks_shown + board.coverage.stocks_hidden} tracked stocks</span></h3>
                <ul className="zb-hidden-list">
                  <li>{Object.entries(board.hidden.by_reason).map(([k, n]) => <span key={k}><span className="zb-reason">{REASONS[k] ?? k}</span> {n}{'  '}</span>)}{board.hidden.total === 0 && <span>Every tracked stock passed the checks.</span>}</li>
                  {board.hidden.examples.map((h) => <li key={h.symbol}><span className="zb-reason">{REASONS[h.reason] ?? h.reason}</span><b>{h.symbol}</b><span className="zb-hidden-detail">{h.detail}</span></li>)}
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
                    <tr><td>Futures open interest</td><td>Dhan daily futures candles (near-month series), topped up nightly. Latest stored day: {board.coverage.oi_latest ? sessionLabel(board.coverage.oi_latest) : '—'}. The one-day change is hidden when it is large enough to be a contract roll, and OI older than 3 days is hidden, because an old figure would read as current positioning.</td></tr>
                    <tr><td>Option chain</td><td>Dhan option chain snapshots for the stocks on the board, read every few minutes in the session. Walls, max pain and the options signal say when the chain they use was read, and grey out when it is older than 15 minutes.</td></tr>
                    <tr><td>Intraday futures OI</td><td>Dhan 1-minute futures candles (near-month), read during the session, give the futures build-up on 5-minute, 15-minute and 1-hour candles. Where none is stored the build-up is left blank.</td></tr>
                    <tr><td>Live price and volume</td><td>Last traded price and the day's volume from Dhan's live market feed socket, saved every second without using any of Dhan's data request limits. Latest packet: {board.coverage.live_latest ? new Date(board.coverage.live_latest).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '—'}. The open stock's panel reads it every second. When the feed is more than 2 minutes old, the price is the last 1-minute candle's close and says so. Each minute is also built into a 1-minute candle from this feed, so the board is rebuilt a few seconds after every minute and the chart shows the forming candle (faded, never used for zones). Dhan's own 1-minute candle replaces the feed one as soon as it is stored.</td></tr>
                    <tr><td>Bid and ask</td><td>Best bid and ask with their quantities, the five best levels with their order counts, and the total buy and sell quantity waiting in the order book, from the same live feed socket in Full mode, saved every second. The open stock's panel reads it every second. If the feed is down, a Dhan quote request every 2 minutes fills in (best level only). Latest read: {board.coverage.depth_latest ? new Date(board.coverage.depth_latest).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '—'}. A read older than 10 minutes shows its time. Where no read is stored, the leaders' buy share is an estimate from candles and says so.</td></tr>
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

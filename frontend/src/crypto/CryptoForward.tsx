import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { apiRequest } from '../api';
import { messageOf } from './cryptoApi';
import { ExecutionStateChip } from '../components/ExecutionStateChip';
import { refreshExecutionState } from '../hooks/useExecutionState';
import { EpesPaper } from './EpesPaper';
import { FailedBreakoutPaper } from './FailedBreakoutPaper';
import { FiveEmaFrozen } from './FiveEmaFrozen';
import { R3PaperCard } from './R3PaperCard';
import { CryptoScanner } from './CryptoScanner';
import { accountLine, testModeLine, todayLine, type VenueState } from '../lib/executionState';

type Summary = { closed_trades: number; wins: number; losses: number; win_rate: number | null; gross_pnl: string; fees: string; slippage: string | null; net_pnl: string; avg_r: string | null;
  funding?: string; equity?: string; starting_capital?: string; max_drawdown_pct?: string | null };
type Trade = { side: string; entry_time: string; exit_time: string | null; entry_fill: string; exit_fill: string; exit_reason: string; net_pnl: string; r_multiple: string | null;
  order_steps?: { step: string; ok: boolean; simulated: boolean; detail: string }[] };
type OpenPos = { side: string; entry_time: string; entry_fill: string; stop_initial: string; target: string; mark: string };
type LiveStatus = { deployment_enabled: boolean; credentials_present: boolean; armed: boolean; can_arm: boolean; confirmation_phrase: string; warning: string; execution: VenueState; limits: { max_contracts: number; leverage: string; allowed_strategies: string[]; max_daily_loss_usd: string; max_trades_per_day: number; max_open_positions: number; max_notional_usd: string } };
type LiveOrder = { id: string; created_at: string; symbol: string; side: string; contracts: number; leverage: number; status: string; block_reason: string | null; delta_order_id: string | null };
type Blocked = { id: string; created_at: string; symbol: string; side: string; contracts: number; block_reason: string | null };
type Forward = {
  id: string; name: string; symbol: string; resolution: string; status: string; contracts: number; start_time: string; last_run_at: string | null; last_error: string | null;
  execute_live?: boolean; label: string; summary: Summary | null; open_positions: OpenPos[]; trades?: Trade[];
  params: { ema?: number; rr?: string; direction?: number; strategy?: string; strategy_name?: string; sizing_mode?: string; sizing_value?: string | null; leverage?: string | null; initial_capital?: string };
};

const num = (v: string | null | undefined, digits = 2) => (v === null || v === undefined || v === '' || Number.isNaN(Number(v)) ? '—' : Number(v).toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits }));
const when = (iso: string | null) => (iso ? new Date(iso).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata', hour12: false }) : '—');
const DIRECTIONS: Record<string, string> = { '-1': 'Sell only', '0': 'Both directions', '1': 'Buy only' };
const sizeLine = (t: Forward) => (t.params.sizing_mode === 'margin_pct' ? `${t.params.sizing_value}% of equity as margin` : t.params.sizing_mode === 'risk_pct'
  ? `${t.params.sizing_value}% of equity risked` : t.params.sizing_mode === 'notional_usd' ? `${t.params.sizing_value} USD per trade` : `${t.contracts} contract(s)`);
const VIEWS = [['tests', 'My tests'], ['live', 'Live orders'], ['studies', 'Paper studies'], ['scanner', 'Scanner']] as const;

/** Paper forward test of the 5 EMA alert-candle strategy on a Delta perpetual. Hypothetical; no order is placed anywhere. */
export function CryptoForward({ symbol, resolution }: { symbol: string; resolution: string }) {
  const [view, setView] = useState<(typeof VIEWS)[number][0]>('tests');
  const [tests, setTests] = useState<Forward[]>([]);
  const [open, setOpen] = useState<Forward | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [rr, setRr] = useState('3');
  const [direction, setDirection] = useState('-1');
  const [contracts, setContracts] = useState('1');
  const [live, setLive] = useState<LiveStatus | null>(null);
  const [orders, setOrders] = useState<LiveOrder[]>([]);
  const [blocked, setBlocked] = useState<Blocked[]>([]);
  const [tf, setTf] = useState(['5m', '15m', '1h'].includes(resolution) ? resolution : '15m');

  const load = useCallback(async () => {
    try { setTests((await apiRequest<{ tests: Forward[] }>('/crypto-delta/forward-tests')).tests); } catch (e) { setError(messageOf(e)); }
  }, []);
  const loadLive = useCallback(async () => {
    try {
      const status = await apiRequest<LiveStatus>('/crypto-delta/live/status');
      setLive(status && status.limits && status.execution ? status : null);
      const list = await apiRequest<{ orders: LiveOrder[]; blocked_attempts?: Blocked[] }>('/crypto-delta/live/orders?limit=30');
      setOrders(Array.isArray(list?.orders) ? list.orders : []);
      setBlocked(Array.isArray(list?.blocked_attempts) ? list.blocked_attempts : []);
    } catch { /* live controls are optional: the paper test works without them */ }
  }, []);
  useEffect(() => { void load(); void loadLive(); }, [load, loadLive]);

  async function act<T>(fn: () => Promise<T>): Promise<T | undefined> {
    setBusy(true); setError('');
    try { return await fn(); } catch (e) { setError(messageOf(e)); return undefined; } finally { setBusy(false); }
  }
  const create = (event: FormEvent) => {
    event.preventDefault();
    void act(async () => {
      const made = await apiRequest<Forward>('/crypto-delta/forward-tests', { method: 'POST', body: JSON.stringify({ symbol, resolution: tf, rr, direction: Number(direction), contracts: Number(contracts) }) });
      setOpen(made); await load();
    });
  };
  const killSwitch = () => void act(async () => { await apiRequest('/crypto-delta/live/disarm', { method: 'POST', body: '{}' }); await loadLive(); void refreshExecutionState(); });
  const setExecuteLive = (t: Forward, enabled: boolean) => void act(async () => {          // one click: no dialog (owner, 30 Nov 2026)
    await apiRequest(`/crypto-delta/live/tests/${t.id}`, { method: 'PUT', body: JSON.stringify({ enabled }) }); await load(); await loadLive(); void refreshExecutionState();
  });
  const show = (id: string) => void act(async () => setOpen(await apiRequest<Forward>(`/crypto-delta/forward-tests/${id}`)));
  const refresh = (id: string) => void act(async () => { setOpen(await apiRequest<Forward>(`/crypto-delta/forward-tests/${id}/refresh`, { method: 'POST', body: '{}' })); await load(); });
  const toggle = (t: Forward) => void act(async () => { await apiRequest(`/crypto-delta/forward-tests/${t.id}/${t.status === 'active' ? 'pause' : 'resume'}`, { method: 'POST', body: '{}' }); await load(); });
  const remove = (id: string) => {
    if (!window.confirm('Delete this paper test and its results?')) return;
    void act(async () => { await apiRequest<void>(`/crypto-delta/forward-tests/${id}`, { method: 'DELETE' }); if (open?.id === id) setOpen(null); await load(); });
  };

  return (
    <section className="crypto-forward" aria-label="Delta forward test">
      <h2>Forward tests (paper)</h2>
      <p className="crypto-sub">Hypothetical paper tests on completed Delta candles, starting when created. A paper test never mixes with real P&amp;L. 5 EMA tests: Delta&apos;s taker fee both ways plus slippage, GST and funding not modelled; only these can be switched live. Strategy lab tests (started from the Strategy lab with &quot;Start paper test&quot;) use the back test engine with GST and funding, and are paper only. Decision support, not investment advice.</p>
      {error && <p role="alert" className="crypto-error">{error}</p>}
      {live && (
        <div className="crypto-live" aria-label="Live order controls">          {/* status and the kill switch stay on every tab: stopping must always be one click */}
          <h3>Live orders <ExecutionStateChip venue={live.execution} onChanged={() => void loadLive()} /></h3>
          <p className="crypto-sub" data-testid="account-mode"><strong>{accountLine(live.execution)}</strong></p>
          <p className="crypto-sub">{todayLine(live.execution)}</p>
          {!live.execution.deployment_flag.enabled && <p className="crypto-sub">Live orders need DELTA_LIVE_EXECUTION_ENABLED set once on the server.</p>}
          {live.armed && <button type="button" className="secondary-button" onClick={killSwitch} disabled={busy}>Kill switch: disarm and cancel unfilled orders</button>}
        </div>
      )}
      <nav className="crypto-tabs" role="tablist" aria-label="Forward test sections">
        {VIEWS.map(([id, label]) => <button key={id} type="button" role="tab" aria-selected={view === id} className={view === id ? 'active' : ''} onClick={() => setView(id)}>{label}</button>)}
      </nav>
      {view === 'tests' && <>
      <form className="crypto-form" onSubmit={create}>
        <label>Contract<input value={symbol} readOnly aria-label="Contract" /></label>
        <label>Candle<select value={tf} onChange={(e) => setTf(e.target.value)}><option value="5m">5m</option><option value="15m">15m</option><option value="1h">1h</option></select></label>
        <label>Side<select value={direction} onChange={(e) => setDirection(e.target.value)}>{Object.entries(DIRECTIONS).map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select></label>
        <label>Target (× stop distance)<input value={rr} onChange={(e) => setRr(e.target.value)} inputMode="decimal" /></label>
        <label>Contracts<input value={contracts} onChange={(e) => setContracts(e.target.value)} inputMode="numeric" /></label>
        <button className="primary-button" type="submit" disabled={busy}>{busy ? 'Working…' : 'Start paper test'}</button>
      </form>
      {tests.length === 0 ? <p className="crypto-sub">No forward tests yet.</p> : (
        <table className="crypto-table">
          <thead><tr><th>Test</th><th>Mode</th><th>Status</th><th>Trades</th><th>Win rate</th><th>Net P&amp;L (USD)</th><th>Updated</th><th /></tr></thead>
          <tbody>{tests.map((t) => (
            <tr key={t.id}>
              <td><button type="button" className="link-button" onClick={() => show(t.id)}>{t.name}</button></td>
              <td data-testid="test-mode">{testModeLine(live?.execution, t.execute_live)}</td>
              <td>{t.status}{t.last_error ? ' · data issue' : ''}</td>
              <td>{t.summary?.closed_trades ?? '—'}</td>
              <td>{t.summary?.win_rate == null ? '—' : `${(t.summary.win_rate * 100).toFixed(1)}%`}</td>
              <td>{num(t.summary?.net_pnl)}</td>
              <td>{when(t.last_run_at)}</td>
              <td><button type="button" className="secondary-button" onClick={() => toggle(t)} disabled={busy}>{t.status === 'active' ? 'Pause' : 'Resume'}</button>{' '}
                {live && live.execution.deployment_flag.enabled && live.credentials_present && !t.params?.strategy && <><button type="button" className={`live-switch-btn ${live.armed && t.execute_live ? 'is-on' : ''}`} aria-pressed={live.armed && !!t.execute_live} onClick={() => setExecuteLive(t, !(live.armed && t.execute_live))} disabled={busy}>{live.armed && t.execute_live ? 'Live orders: ON' : 'Live orders: OFF'}</button>{' '}</>}
                <button type="button" className="secondary-button" onClick={() => remove(t.id)} disabled={busy}>Delete</button></td>
            </tr>))}
          </tbody>
        </table>
      )}
      {open && (
        <div className="crypto-forward-detail">
          <h3>{open.name} <button type="button" className="secondary-button" onClick={() => refresh(open.id)} disabled={busy}>Refresh now</button></h3>
          {open.params?.strategy
            ? <p className="crypto-sub">Started {when(open.start_time)} IST · {open.params.strategy_name} · {open.resolution} · {sizeLine(open)} · leverage {open.params.leverage ?? 'default'}x · starting capital {open.params.initial_capital} USD · paper only</p>
            : <p className="crypto-sub">Started {when(open.start_time)} IST · {open.contracts} contract(s) · target {open.params.rr}× · {DIRECTIONS[String(open.params.direction)]}</p>}
          {open.last_error && <p role="alert" className="crypto-error">Latest data problem: {open.last_error}. Showing the last good result.</p>}
          {open.summary && (open.params?.strategy
            ? <p>Closed {open.summary.closed_trades} · wins {open.summary.wins} · gross {num(open.summary.gross_pnl)} · fees {num(open.summary.fees)} · funding {num(open.summary.funding)} · net {num(open.summary.net_pnl)} · wallet {num(open.summary.equity)} · max drawdown {open.summary.max_drawdown_pct ?? '—'}% · avg R {num(open.summary.avg_r)}</p>
            : <p>Closed {open.summary.closed_trades} · wins {open.summary.wins} · gross {num(open.summary.gross_pnl)} · fees {num(open.summary.fees)} · slippage {num(open.summary.slippage)} · net {num(open.summary.net_pnl)} · avg R {num(open.summary.avg_r)}</p>)}
          {open.open_positions.length > 0 && (
            <p>Open (paper): {open.open_positions.map((p) => `${p.side} from ${num(p.entry_fill)}, stop ${num(p.stop_initial)}, target ${num(p.target)}, mark ${num(p.mark)}`).join('; ')}</p>
          )}
          {(open.trades ?? []).length === 0 ? <p className="crypto-sub">{open.params?.strategy ? 'No closed trades yet. Signals are checked at each candle close.' : 'No closed trades yet. A trade needs an alert candle and then a break of its extreme.'}</p> : (
            <table className="crypto-table">
              <thead><tr><th>Entry (IST)</th><th>Side</th><th>Entry</th><th>Exit</th><th>Reason</th><th>Net (USD)</th><th>R</th><th>Order steps (simulated)</th></tr></thead>
              <tbody>{[...(open.trades ?? [])].reverse().map((t) => (
                <tr key={t.entry_time}><td>{when(t.entry_time)}</td><td>{t.side}</td><td>{num(t.entry_fill)}</td><td>{num(t.exit_fill)}</td><td>{t.exit_reason}</td><td>{num(t.net_pnl)}</td><td>{num(t.r_multiple)}</td>
                  <td>{t.order_steps ? <details><summary>{t.order_steps.every((x) => x.ok) ? 'Simulated: bracket read back in mock' : 'Simulated: protection failure'}</summary>
                    <ol>{t.order_steps.map((x) => <li key={x.step}>{x.step.replace('_', ' ')}: {x.detail}</li>)}</ol><small>Not sent to Delta. Nothing here is Delta&apos;s confirmation.</small></details> : '—'}</td></tr>))}
              </tbody>
            </table>
          )}
        </div>
      )}
      </>}
      {view === 'live' && (live ? (
        <div className="crypto-live">
          <p className="crypto-sub">Limits: {live.limits.max_contracts} contract, leverage {live.limits.leverage}, daily loss cap {live.limits.max_daily_loss_usd} USD, notional cap {live.limits.max_notional_usd} USD.</p>
          <p className="crypto-sub">Turn real orders on with the Live orders button on a test under My tests. It is off again after every restart.</p>
          <h4>Live order ledger (real orders only)</h4>
          {orders.length === 0 ? <p className="crypto-sub">No order has been sent to Delta.</p> : (
            <table className="crypto-table"><thead><tr><th>Time</th><th>Contract</th><th>Side</th><th>Lev</th><th>Status</th><th>Delta said</th></tr></thead>
              <tbody>{orders.map((o) => <tr key={o.id}><td>{when(o.created_at)}</td><td>{o.symbol}</td><td>{o.side}</td><td>{o.leverage}x</td><td>{o.status}</td><td>{o.block_reason ?? '—'}</td></tr>)}</tbody></table>
          )}
          <h4>Blocked attempts (never sent to Delta)</h4>
          {blocked.length === 0 ? <p className="crypto-sub">No attempt was blocked.</p> : (
            <table className="crypto-table"><thead><tr><th>Time</th><th>Contract</th><th>Side</th><th>Why it was blocked</th></tr></thead>
              <tbody>{blocked.map((o) => <tr key={o.id}><td>{when(o.created_at)}</td><td>{o.symbol}</td><td>{o.side}</td><td>{o.block_reason ?? '—'}</td></tr>)}</tbody></table>
          )}
        </div>
      ) : <p className="crypto-sub">Live order status is not available.</p>)}
      {view === 'studies' && <><FiveEmaFrozen /><FailedBreakoutPaper /><EpesPaper /><R3PaperCard /></>}
      {view === 'scanner' && <CryptoScanner />}
    </section>
  );
}

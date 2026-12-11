import { DhanReconciliation } from '../components/DhanReconciliation';
import { useEffect, useId, useMemo, useState } from 'react';
import {
  CalendarDays, ChevronLeft, ChevronRight, Pencil, Plus, Search, Trash2, Upload, X,
} from 'lucide-react';
import { apiRequest } from '../api';
import { formatIST } from '../lib/formatIST';
import {
  formatMoney, formatQuantity, localDateTime, type WorkspaceState,
} from '../components/useWorkspace';
import { DhanTradeAndCashHistory } from './Activity';

type JournalTrade = WorkspaceState['journalTrades'][number];

/** Total charges and the result before charges over closed trades; null when any closed trade lacks its charges or net result (never counted as zero). */
export function journalCharges(trades: { exit_time: string | null; net_pnl: string | null; fees: string | null; fees_estimated?: boolean }[]): { charges: number; gross: number; trades: number; estimated: boolean } | null {
  const closed = trades.filter((t) => t.exit_time !== null);
  if (!closed.length || closed.some((t) => t.net_pnl === null || t.fees === null || !Number.isFinite(Number(t.fees)) || !Number.isFinite(Number(t.net_pnl)))) return null;
  const charges = closed.reduce((sum, t) => sum + Number(t.fees), 0);
  const net = closed.reduce((sum, t) => sum + Number(t.net_pnl), 0);
  return { charges, gross: net + charges, trades: closed.length, estimated: closed.some((t) => t.fees_estimated) };
}
type SortKey = 'instrument' | 'strategy' | 'setup' | 'side' | 'asset_class' | 'quantity' | 'entry_time' | 'exit_time' | 'net_pnl';

const WEEKDAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
const numberValue = (value: string | null | undefined) => value === null || value === undefined ? null : Number(value);

type AnnotationField = 'notes' | 'tags' | 'strategy' | 'setup';
type AnnotationOptions = { strategies: string[]; setups: string[]; tags: string[] };

function InlineAnnotation({
  value,
  placeholder,
  options = [],
  field,
  onSave,
}: {
  value: string;
  placeholder: string;
  options?: string[];
  field: AnnotationField;
  onSave: (value: string | string[]) => Promise<void>;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(value);
  const [error, setError] = useState(false);
  const listId = useId();
  useEffect(() => {
    if (!editing) setDraft(value);
  }, [editing, value]);

  async function save() {
    setEditing(false);
    setError(false);
    const next = draft.trim();
    const unchanged = next === value;
    if (unchanged) return;
    try {
      await onSave(field === 'tags' ? next.split(',').map((tag) => tag.trim()).filter(Boolean) : next);
    } catch {
      setError(true);
    }
  }

  function cancel() {
    setDraft(value);
    setEditing(false);
  }

  if (editing) return <span className="journal-inline-edit-wrap">
    <input
      className="journal-inline-edit"
      aria-label={`Edit ${field}`}
      list={field === 'strategy' || field === 'setup' || field === 'tags' ? listId : undefined}
      maxLength={field === 'notes' ? 4000 : field === 'tags' ? 1300 : 100}
      value={draft}
      onChange={(event) => setDraft(event.target.value)}
      onBlur={() => void save()}
      onKeyDown={(event) => {
        if (event.key === 'Escape') { event.preventDefault(); cancel(); }
        if (event.key === 'Enter') { event.preventDefault(); void save(); }
      }}
      autoFocus
    />
    {options.length > 0 && <datalist id={listId}>{options.map((option) => <option value={option} key={option} />)}</datalist>}
    {error && <small className="journal-annotation-error">Save failed</small>}
  </span>;

  return <span
    className={`journal-inline-value${value ? '' : ' journal-annotation-placeholder'}`}
    title={value || placeholder}
    tabIndex={0}
    onClick={() => setEditing(true)}
    onKeyDown={(event) => {
      if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); setEditing(true); }
    }}
  >{value || placeholder}{error && <small className="journal-annotation-error"> · Save failed</small>}</span>;
}

function localDate(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, '0');
  const day = String(date.getDate()).padStart(2, '0');
  return `${year}-${month}-${day}`;
}

function activityDate(trade: JournalTrade): string {
  if (trade.calendar_date) return trade.calendar_date;
  return localDate(trade.exit_time ?? trade.entry_time);
}

function optionDescription(trade: JournalTrade): string {
  if (trade.asset_class !== 'option') return trade.asset_class;
  return [trade.option_type, trade.strike, trade.expiry?.slice(0, 10)].filter(Boolean).join(' · ');
}

export function JournalPage({ workspace }: { workspace: Pick<WorkspaceState, 'cancelEditingTrade' | 'currency' | 'editingTrade' | 'journalAnalytics' | 'journalAssetClass' | 'journalBreakdown' | 'journalCurrency' | 'journalHasExit' | 'journalTrades' | 'journalLoadState' | 'journalLoadError' | 'removeJournalTrade' | 'refreshJournalTrades' | 'saveJournalNotes' | 'setJournalAssetClass' | 'setJournalCurrency' | 'setJournalHasExit' | 'startEditingTrade' | 'submitJournalTrade' | 'valuation'> }) {
  const {
    cancelEditingTrade,
    editingTrade,
    journalAnalytics,
    journalAssetClass,
    journalBreakdown,
    journalCurrency,
    journalHasExit,
    journalTrades,
    journalLoadState,
    journalLoadError,
    removeJournalTrade,
    refreshJournalTrades,
    setJournalAssetClass,
    setJournalCurrency,
    setJournalHasExit,
    startEditingTrade,
    submitJournalTrade,
  } = workspace;
  const [entryOpen, setEntryOpen] = useState(false);
  const [strategyFilter, setStrategyFilter] = useState('');
  const [setupFilter, setSetupFilter] = useState('');
  const [sideFilter, setSideFilter] = useState('');
  const [assetFilter, setAssetFilter] = useState('');
  const [search, setSearch] = useState('');
  const [dateFrom, setDateFrom] = useState('');
  const [dateTo, setDateTo] = useState('');
  const [selectedDate, setSelectedDate] = useState('');
  const [calendarMonth, setCalendarMonth] = useState(() => {
    const now = new Date();
    return new Date(now.getFullYear(), now.getMonth(), 1);
  });
  const [backfillBusy, setBackfillBusy] = useState(false);
  const [csvBusy, setCsvBusy] = useState(false);
  const [brokerImportMessage, setBrokerImportMessage] = useState('');
  const [journalView, setJournalView] = useState<'trades' | 'fills' | 'broker-history'>('trades');
  const [annotationOptions, setAnnotationOptions] = useState<AnnotationOptions>({ strategies: [], setups: [], tags: [] });
  const [sort, setSort] = useState<{ key: SortKey; direction: 'asc' | 'desc' }>({
    key: 'entry_time',
    direction: 'desc',
  });

  const strategies = useMemo(() => uniqueOptions([
    ...annotationOptions.strategies,
    ...journalTrades.map((trade) => trade.strategy ?? ''),
  ]), [annotationOptions.strategies, journalTrades]);
  const setups = useMemo(() => uniqueOptions([
    ...annotationOptions.setups,
    ...journalTrades.map((trade) => trade.setup ?? ''),
  ]), [annotationOptions.setups, journalTrades]);
  useEffect(() => {
    void apiRequest<AnnotationOptions>('/trades/annotation-options').then(setAnnotationOptions).catch(() => undefined);
  }, []);
  // The filter dropdowns list only what has trades in the shown currency: an option with zero trades is a dead end. (Inline editing still suggests every known name.)
  const countBy = (pick: (trade: JournalTrade) => string | null | undefined) => {
    const counts = new Map<string, number>();
    journalTrades.filter((trade) => trade.currency === journalCurrency).forEach((trade) => { const v = (pick(trade) ?? '').trim(); if (v) counts.set(v, (counts.get(v) ?? 0) + 1); });
    return [...counts.entries()].sort((a, b) => a[0].localeCompare(b[0]));
  };
  const filterStrategies = useMemo(() => countBy((t) => t.strategy), [journalTrades, journalCurrency]); // eslint-disable-line react-hooks/exhaustive-deps
  const filterSetups = useMemo(() => countBy((t) => t.setup), [journalTrades, journalCurrency]); // eslint-disable-line react-hooks/exhaustive-deps
  const currencyHasTrades = journalTrades.some((trade) => trade.currency === journalCurrency);
  const daySummaries = useMemo(
    () => new Map((journalAnalytics?.daily ?? []).map((item) => [item.date, item])),
    [journalAnalytics],
  );
  const filteredTrades = useMemo(() => {
    const query = search.trim().toLocaleLowerCase();
    const rows = journalTrades.filter((trade) => {
      const day = activityDate(trade);
      return trade.currency === journalCurrency
        && (!strategyFilter || trade.strategy?.toLocaleLowerCase() === strategyFilter.toLocaleLowerCase())
        && (!setupFilter || trade.setup?.toLocaleLowerCase() === setupFilter.toLocaleLowerCase())
        && (!sideFilter || trade.side === sideFilter)
        && (!assetFilter || trade.asset_class === assetFilter)
        && (!dateFrom || day >= dateFrom)
        && (!dateTo || day <= dateTo)
        && (!selectedDate || day === selectedDate)
        && (!query || [trade.instrument, trade.strategy, trade.setup, trade.notes, ...trade.tags].some((value) => value?.toLocaleLowerCase().includes(query)));
    });
    const direction = sort.direction === 'asc' ? 1 : -1;
    return rows.sort((left, right) => {
      const first = left[sort.key];
      const second = right[sort.key];
      if (sort.key === 'net_pnl' || sort.key === 'quantity') {
        const a = numberValue(first as string | null);
        const b = numberValue(second as string | null);
        if (a === null || b === null) return a === b ? 0 : a === null ? 1 : -1;
        return (a - b) * direction;
      }
      return String(first ?? '').localeCompare(String(second ?? ''), undefined, { numeric: true }) * direction;
    });
  }, [journalTrades, journalCurrency, strategyFilter, setupFilter, sideFilter, assetFilter, dateFrom, dateTo, selectedDate, search, sort]);

  // The KPI cards follow the same filters as the table. The server computes them (closed-trade
  // analytics for the chosen date range / strategy / setup / side / market), so they update live
  // as a filter changes and no Apply button is needed.
  const kpiQuery = useMemo(() => {
    const params = new URLSearchParams({ currency: journalCurrency });
    const from = selectedDate || dateFrom;
    const to = selectedDate || dateTo;
    if (from) params.set('date_from', from);
    if (to) params.set('date_to', to);
    if (strategyFilter) params.set('strategy', strategyFilter);
    if (setupFilter) params.set('setup', setupFilter);
    if (sideFilter) params.set('side', sideFilter);
    if (assetFilter) params.set('asset_class', assetFilter);
    return params.toString();
  }, [journalCurrency, selectedDate, dateFrom, dateTo, strategyFilter, setupFilter, sideFilter, assetFilter]);
  const hasKpiFilter = Boolean(dateFrom || dateTo || selectedDate || strategyFilter || setupFilter || sideFilter || assetFilter);
  const [filteredAnalytics, setFilteredAnalytics] = useState<typeof journalAnalytics>(null);
  useEffect(() => {
    if (!hasKpiFilter) { setFilteredAnalytics(null); return undefined; }
    let cancelled = false;
    apiRequest<NonNullable<typeof journalAnalytics>>(`/trades/analytics/journal?${kpiQuery}`)
      .then((data) => { if (!cancelled) setFilteredAnalytics(data); })
      .catch(() => { if (!cancelled) setFilteredAnalytics(null); });
    return () => { cancelled = true; };
  }, [hasKpiFilter, kpiQuery, journalTrades]);
  const serverKpi = hasKpiFilter ? filteredAnalytics : journalAnalytics;
  // The search box narrows the table, so the headline numbers must follow it. The server has no search filter, so with text in the box the net, wins, losses and win rate are recomputed from the
  // closed trades shown; the measures that need the full series (profit factor, expectancy, drawdown) are shown as unknown rather than left describing a different set of trades.
  const kpiAnalytics = useMemo(() => {
    if (!search.trim() || !serverKpi) return serverKpi;
    const closed = filteredTrades.filter((trade) => trade.exit_time !== null && trade.net_pnl !== null);
    const nets = closed.map((trade) => Number(trade.net_pnl));
    const wins = nets.filter((n) => n > 0).length;
    const total = nets.reduce((a, b) => a + b, 0);
    return { ...serverKpi, net_pnl: closed.length ? total.toFixed(2) : null, wins, losses: nets.filter((n) => n <= 0).length, win_rate: closed.length ? Number(((wins / closed.length) * 100).toFixed(1)) : null,
      profit_factor: null, expectancy: null, max_drawdown: null, trades_logged: closed.length } as typeof serverKpi;
  }, [search, serverKpi, filteredTrades]);

  // Charges and the result before charges, from the closed trades the table shows: known only when every one of them has its charges.
  const chargeSplit = useMemo(() => journalCharges(journalView === 'trades' ? filteredTrades : []), [journalView, filteredTrades]);

  function uniqueOptions(values: string[]) {
    const options = new Map<string, string>();
    values.forEach((value) => {
      const clean = value.trim();
      if (clean) options.set(clean.toLocaleLowerCase(), options.get(clean.toLocaleLowerCase()) ?? clean);
    });
    return [...options.values()].sort((left, right) => left.localeCompare(right));
  }

  async function saveAnnotation(trade: JournalTrade, field: AnnotationField, value: string | string[]) {
    await apiRequest(`/trades/${trade.annotation_id ?? trade.id}/annotations`, {
      method: 'PATCH',
      body: JSON.stringify({ [field]: value }),
    });
    await refreshJournalTrades(journalView === 'fills' ? 'fills' : 'trades');
    const refreshed = await apiRequest<AnnotationOptions>('/trades/annotation-options');
    setAnnotationOptions(refreshed);
  }

  async function setJournalViewAndRefresh(view: 'trades' | 'fills') {
    setJournalView(view);
    await refreshJournalTrades(view);
  }

  const year = calendarMonth.getFullYear();
  const month = calendarMonth.getMonth();
  const monthDayCount = new Date(year, month + 1, 0).getDate();
  const leadingDays = new Date(year, month, 1).getDay();
  const calendarDays: (number | null)[] = [
    ...Array.from({ length: leadingDays }, () => null),
    ...Array.from({ length: monthDayCount }, (_, index) => index + 1),
  ];
  while (calendarDays.length % 7 !== 0) calendarDays.push(null);
  const monthLabel = calendarMonth.toLocaleDateString('en-GB', { month: 'long', year: 'numeric' });

  function toggleSort(key: SortKey) {
    setSort((current) => ({
      key,
      direction: current.key === key && current.direction === 'asc' ? 'desc' : 'asc',
    }));
  }

  function clearFilters() {
    setStrategyFilter('');
    setSetupFilter('');
    setSideFilter('');
    setAssetFilter('');
    setSearch('');
    setDateFrom('');
    setDateTo('');
    setSelectedDate('');
  }

  async function backfillDhanTrades() {
    setBackfillBusy(true);
    setBrokerImportMessage('');
    try {
      const result = await apiRequest<{
        inserted: number;
        updated: number;
        skipped?: number;
        records_received?: number;
        note?: string | null;
        years: {
          year: number;
          http_status: number | null;
          trades_imported: number;
          status: string;
          reason?: string;
        }[];
      }>('/brokers/dhan/trades/backfill', { method: 'POST' });
      await refreshJournalTrades();
      setBrokerImportMessage(
        `Backfill complete: Dhan returned ${result.records_received ?? '—'} trade records · ${result.inserted} new · ${result.updated} already stored · ${result.skipped ?? 0} skipped.${result.note ? ` ${result.note}` : ''} ${result.years.map((item) => `${item.year} HTTP ${item.http_status ?? '—'} · ${item.trades_imported} trades${item.reason ? ` (${item.reason})` : ''}`).join(' | ')}`,
      );
    } catch (error) {
      setBrokerImportMessage(error instanceof Error ? error.message : 'Dhan trade backfill failed.');
    } finally {
      setBackfillBusy(false);
    }
  }

  async function importDhanCsv(file: File | undefined) {
    if (!file) return;
    if (file.size > 4_000_000) {
      setBrokerImportMessage('Dhan CSV files must be 4 MB or smaller.');
      return;
    }
    setCsvBusy(true);
    setBrokerImportMessage('');
    try {
      const result = await apiRequest<{
        inserted: number;
        updated: number;
        records_received: number;
      }>('/brokers/dhan/trades/import-csv', {
        method: 'POST',
        body: JSON.stringify({ csv_content: await file.text() }),
      });
      await refreshJournalTrades();
      setBrokerImportMessage(
        `Imported ${result.inserted} Dhan CSV trades; updated ${result.updated} of ${result.records_received} rows.`,
      );
    } catch (error) {
      setBrokerImportMessage(error instanceof Error ? error.message : 'Dhan CSV import failed.');
    } finally {
      setCsvBusy(false);
    }
  }

  const sortButton = (label: string, key: SortKey) => (
    <button className="journal-sort-button" type="button" onClick={() => toggleSort(key)}>
      {label}{sort.key === key ? <span aria-hidden="true">{sort.direction === 'asc' ? ' ↑' : ' ↓'}</span> : null}
    </button>
  );

  return (
    <div className="journal-page">
      <header className="journal-heading journal-heading-slim">
        <div className="journal-heading-actions">
        <button className="secondary-button journal-add-button" type="button" onClick={() => {
          if (editingTrade) cancelEditingTrade();
          setEntryOpen(true);
          setJournalHasExit(false);
        }}>
          <Plus size={16} /> Add trade
        </button>
        <button className="secondary-button" type="button" onClick={() => void backfillDhanTrades()} disabled={backfillBusy || csvBusy}>
          {backfillBusy ? 'Backfilling…' : 'Backfill trade history'}
        </button>
        <label className="secondary-button journal-import-button">
          <Upload size={15} /> {csvBusy ? 'Importing…' : 'Import Dhan CSV'}
          <input type="file" accept=".csv,text/csv" disabled={csvBusy || backfillBusy} onChange={(event) => {
            void importDhanCsv(event.currentTarget.files?.[0]);
            event.currentTarget.value = '';
          }} />
        </label>
        </div>
      </header>
      {brokerImportMessage && <p className="data-note" role="status">{brokerImportMessage}</p>}

      <div className="journal-toolbar" aria-label="Trade filters">
        <label>From<input type="date" value={dateFrom} onChange={(event) => setDateFrom(event.target.value)} /></label>
        <label>To<input type="date" value={dateTo} onChange={(event) => setDateTo(event.target.value)} /></label>
        <label>Currency<select value={journalCurrency} onChange={(event) => setJournalCurrency(event.target.value)}><option value="USD">USD</option><option value="INR">INR</option></select></label>
        <label>Strategy<select value={strategyFilter} onChange={(event) => setStrategyFilter(event.target.value)}><option value="">All strategies</option>{filterStrategies.map(([strategy, count]) => <option value={strategy} key={strategy}>{strategy} ({count})</option>)}</select></label>
        <label>Setup<select value={setupFilter} onChange={(event) => setSetupFilter(event.target.value)}><option value="">All setups</option>{filterSetups.map(([setup, count]) => <option value={setup} key={setup}>{setup} ({count})</option>)}</select></label>
        <label>Side<select value={sideFilter} onChange={(event) => setSideFilter(event.target.value)}><option value="">All sides</option><option value="long">Long</option><option value="short">Short</option></select></label>
        <label>Market<select value={assetFilter} onChange={(event) => setAssetFilter(event.target.value)}><option value="">All markets</option><option value="equity">Equity</option><option value="future">Future</option><option value="option">Option</option></select></label>
        {(dateFrom || dateTo || selectedDate || strategyFilter || setupFilter || sideFilter || assetFilter || search) && <button className="journal-clear-filters" type="button" onClick={clearFilters}><X size={13} /> Clear filters</button>}
      </div>

      {kpiAnalytics && (
        <section className="journal-summary" aria-label="Journal performance">
          {[
            { label: 'Net realized P&L', value: kpiAnalytics.net_pnl === null ? '—' : formatMoney(kpiAnalytics.net_pnl, journalCurrency), tone: kpiAnalytics.net_pnl === null ? '' : Number(kpiAnalytics.net_pnl) >= 0 ? 'positive' : 'negative', note: hasKpiFilter ? 'closed trades, filtered' : 'all closed trades' },
            ...(chargeSplit ? [
              { label: 'Charges', value: formatMoney(chargeSplit.charges.toFixed(2), journalCurrency), tone: 'negative', note: `${chargeSplit.trades} closed trades${chargeSplit.estimated ? ' · some estimated' : ''}` },
              { label: 'Before charges', value: formatMoney(chargeSplit.gross.toFixed(2), journalCurrency), tone: chargeSplit.gross >= 0 ? 'positive' : 'negative', note: 'net P&L + charges' },
            ] : []),
            { label: 'Win rate', value: kpiAnalytics.win_rate === null ? '—' : `${kpiAnalytics.win_rate}%`, tone: '', note: `${kpiAnalytics.wins} wins · ${kpiAnalytics.losses} losses` },
            { label: 'Profit factor', value: kpiAnalytics.profit_factor ?? '—', tone: '', note: 'money won ÷ money lost' },
            { label: 'Max drawdown', value: kpiAnalytics.max_drawdown === null ? '—' : formatMoney(kpiAnalytics.max_drawdown, journalCurrency), tone: kpiAnalytics.max_drawdown !== null && Number(kpiAnalytics.max_drawdown) > 0 ? 'negative' : '', note: 'largest fall from a high' },
            { label: 'Expectancy', value: kpiAnalytics.expectancy === null ? '—' : formatMoney(kpiAnalytics.expectancy, journalCurrency), tone: '', note: 'average per closed trade' },
          ].map((k) => <div key={k.label}><span>{k.label}</span><strong className={k.tone}>{k.value}</strong><small>{k.note}</small></div>)}
        </section>
      )}
      {kpiAnalytics && (kpiAnalytics.unpriced_closed_trades || kpiAnalytics.includes_estimated_charges) ? <p className="journal-caveat">{kpiAnalytics.unpriced_closed_trades ? `${kpiAnalytics.unpriced_closed_trades} matched trades lack charge data. ` : ''}{kpiAnalytics.includes_estimated_charges ? 'Includes ESTIMATED charges for fills Dhan has not priced yet.' : ''}</p> : null}
      {kpiAnalytics && (
        <details className="journal-checks"><summary>Check the numbers ({kpiAnalytics.trades_logged} records)</summary>
          <p>Broker executions from Dhan are read-only; manual trades remain separately labelled. Realized broker P&amp;L is calculated from matched fills with FIFO and is unavailable when provider charges are missing. Expired outcomes unknown are excluded from realized metrics.</p>
          <p>{kpiAnalytics.fill_count} fills + {kpiAnalytics.manual_trade_count} manual = {kpiAnalytics.trades_logged} records. {kpiAnalytics.fifo_match_slices} FIFO match slices + {kpiAnalytics.manual_trade_count} manual records · {kpiAnalytics.matched_closed_trades} closed trades.</p>
          <p>{kpiAnalytics.real_open_positions} real open · {kpiAnalytics.unattributed_fill_rows} unattributable · {kpiAnalytics.expired_trades} expired · {kpiAnalytics.unmatched_fill_rows} unmatched. {kpiAnalytics.fill_reconciliation}</p>
        </details>
      )}
      {journalCurrency === 'INR' && <details className="journal-recon"><summary>Reconcile with Dhan (Closed today vs the journal)</summary><DhanReconciliation /></details>}

      <div className="journal-main-grid">
        <section className="data-section journal-calendar-panel">
          <div className="section-heading">
            <div><p className="eyebrow">TRADE ACTIVITY</p><h2>Monthly calendar</h2></div>
            <div className="journal-calendar-controls">
              <button type="button" aria-label="Previous month" disabled={year === 2023 && month === 0} onClick={() => setCalendarMonth(new Date(year, month - 1, 1))}><ChevronLeft size={16} /></button>
              <strong>{monthLabel}</strong>
              <button type="button" aria-label="Next month" onClick={() => setCalendarMonth(new Date(year, month + 1, 1))}><ChevronRight size={16} /></button>
            </div>
          </div>
          <div className="journal-calendar-grid" role="grid" aria-label={`${monthLabel} trade activity calendar`}>
            {WEEKDAYS.map((day) => <span className="journal-weekday" role="columnheader" key={day}>{day}</span>)}
            {calendarDays.map((day, index) => {
              if (day === null) return <span className="journal-calendar-empty" role="gridcell" key={`empty-${index}`} />;
              const date = `${year}-${String(month + 1).padStart(2, '0')}-${String(day).padStart(2, '0')}`;
              const activity = daySummaries.get(date);
              const count = activity?.trade_count ?? 0;
              return (
                <button
                  className={`journal-calendar-day${count ? ' has-trades' : ''}${selectedDate === date ? ' selected' : ''}${activity?.realized_pnl === null || activity?.realized_pnl === undefined ? '' : Number(activity.realized_pnl) >= 0 ? ' positive' : ' negative'}`}
                  type="button"
                  role="gridcell"
                  aria-label={`${date}, ${count} recorded trades${selectedDate === date ? ', selected' : ''}`}
                  aria-pressed={selectedDate === date}
                  key={date}
                  onClick={() => setSelectedDate((current) => current === date ? '' : date)}
                >
                  <span>{day}</span>
                  {count > 0 && <small>{count} trade{count === 1 ? '' : 's'}</small>}
                  {count > 0 && <small className="journal-day-pnl">{activity?.realized_pnl === null || activity?.realized_pnl === undefined ? '—' : formatMoney(activity.realized_pnl, journalCurrency)}</small>}
                </button>
              );
            })}
          </div>
          <p className="journal-calendar-note"><CalendarDays size={13} /> Select a date to filter the history. Dates and realized P&amp;L use the exchange-local close day.</p>
        </section>

        <section className="data-section journal-breakdown-panel">
          <div className="section-heading"><div><p className="eyebrow">PERFORMANCE REVIEW</p><h2>Trades by strategy</h2></div></div>
          {journalLoadState === 'idle' || journalLoadState === 'loading' ? <div className="table-empty">Loading trade analytics…</div> : journalLoadState === 'failed' ? <div className="error-message" role="alert">Trade analytics unavailable: {journalLoadError} <button type="button" onClick={() => void refreshJournalTrades().catch(() => undefined)}>Retry</button></div> : journalBreakdown.length === 0 ? <div className="table-empty">No strategy results for {journalCurrency}.</div> : (
            <div className="table-scroll">
              <table>
                <thead><tr><th>Strategy</th><th>Closed</th><th>W / L</th><th>Net P&amp;L</th><th>Profit factor</th></tr></thead>
                <tbody>{journalBreakdown.map((row) => <tr key={row.key}>
                  <td className="instrument-cell">{row.key}</td><td>{row.closed_trades}</td><td>{row.wins} / {row.losses}</td>
                  <td className={Number(row.net_pnl) >= 0 ? 'positive' : 'negative'}>{formatMoney(row.net_pnl, journalCurrency)}</td>
                  <td>{row.profit_factor ?? '—'}</td>
                </tr>)}</tbody>
              </table>
            </div>
          )}
          <div className="journal-limitation">Unassigned closed trades are included in the “untagged” bucket. Annotations do not affect realized metrics.</div>
        </section>
      </div>

      <section className="data-section journal-history-panel">
        <div className="section-heading journal-history-heading">
          <div><p className="eyebrow">TRADE HISTORY</p><h2>Recorded trades <span className="section-count">{filteredTrades.length} shown</span></h2></div>
          <div className="journal-view-toggle" role="tablist" aria-label="Journal view">
            <button type="button" role="tab" aria-selected={journalView === 'trades'} className={journalView === 'trades' ? 'active' : ''} onClick={() => void setJournalViewAndRefresh('trades')}>Trades</button>
            <button type="button" role="tab" aria-selected={journalView === 'fills'} className={journalView === 'fills' ? 'active' : ''} onClick={() => void setJournalViewAndRefresh('fills')}>Fills</button>
            <button type="button" role="tab" aria-selected={journalView === 'broker-history'} className={journalView === 'broker-history' ? 'active' : ''} onClick={() => setJournalView('broker-history')}>Broker history</button>
          </div>
          {journalView !== 'broker-history' && <label className="journal-search"><Search size={15} /><input aria-label="Search trades" value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search instrument, strategy, setup, notes, tags…" /></label>}
        </div>
        {journalView !== 'broker-history' && journalAnalytics && <p className="journal-row-reconciliation">
          {journalView === 'trades'
            ? `${journalTrades.length} trade rows: ${journalAnalytics.fifo_match_slices} FIFO match slices + ${journalAnalytics.manual_trade_count} manual trade. ${journalTrades.length === journalAnalytics.matched_closed_trades ? 'Counts reconcile.' : `Count mismatch: expected ${journalAnalytics.matched_closed_trades} closed trades.`}`
            : `${journalTrades.length} fill rows · ${journalAnalytics.fill_count} Dhan fills. ${journalTrades.length === journalAnalytics.fill_count ? 'Counts reconcile.' : `Count mismatch: expected ${journalAnalytics.fill_count} fills.`}`}
        </p>}
        {journalView !== 'broker-history' && journalAnalytics && journalAnalytics.unattributed_fill_rows > 0 && <p className="journal-data-quality" role="status">Data quality: {journalAnalytics.unattributed_fill_rows} fill is unattributable (including security ID 0 with no symbol); excluded from real open positions.</p>}
        {journalView === 'broker-history' ? <DhanTradeAndCashHistory /> : journalLoadState === 'idle' || journalLoadState === 'loading' ? <div className="table-empty">Loading trades…</div> : journalLoadState === 'failed' ? <div className="error-message" role="alert">Trades unavailable: {journalLoadError} <button type="button" onClick={() => void refreshJournalTrades(journalView === 'fills' ? 'fills' : 'trades').catch(() => undefined)}>Retry</button></div> : filteredTrades.length === 0 ? <div className="table-empty">{!currencyHasTrades && journalTrades.length > 0 ? `No ${journalCurrency} trades. Your recorded trades are in ${[...new Set(journalTrades.map((trade) => trade.currency))].join(', ')}.` : !currencyHasTrades ? `No ${journalCurrency} trades recorded yet.` : 'No trades match these filters.'}</div> : (
          <div className="table-scroll journal-table-scroll">
            <table className="journal-table">
              <thead><tr>
                <th>{sortButton('Instrument', 'instrument')}</th><th>{sortButton('Market', 'asset_class')}</th><th>{sortButton('Side', 'side')}</th>
                <th>{sortButton('Size', 'quantity')}</th>
                {journalView === 'trades'
                  ? <><th>{sortButton('Entry', 'entry_time')}</th><th>{sortButton('Exit', 'exit_time')}</th></>
                  : <th>{sortButton('Fill time', 'entry_time')}</th>}
                <th>{sortButton('Net P&L', 'net_pnl')}</th><th>Fees</th>
                <th>{sortButton('Strategy', 'strategy')}</th><th>{sortButton('Setup', 'setup')}</th>
                <th>Notes</th><th>Tags</th><th>Source</th>
                {journalView === 'trades' ? <th>Status</th> : <th>Match state</th>}
                <th>Actions</th>
              </tr></thead>
              <tbody>{filteredTrades.map((trade) => (
                <tr key={trade.id}>
                  <td className="instrument-cell">{trade.instrument}<small className="trade-subtext">{trade.currency}</small></td>
                  <td>{optionDescription(trade)}</td>
                  <td>{trade.source_side ? trade.source_side : <span className={`journal-side-badge ${trade.side === 'long' ? 'long' : 'short'}`}>{trade.side}</span>}</td>
                  <td>{formatQuantity(trade.quantity)} × {formatQuantity(trade.multiplier)}</td>
                  {journalView === 'trades' ? <>
                    <td>{formatIST(trade.entry_time)}<small className="trade-subtext">{formatMoney(trade.entry_price, trade.currency)} · {trade.entry_fill_id ? `fill ${trade.entry_fill_id.slice(0, 8)}` : 'manual'}</small></td>
                    <td>{trade.exit_time ? <>{formatIST(trade.exit_time)}<small className="trade-subtext">{trade.exit_price ? formatMoney(trade.exit_price, trade.currency) : ''}{trade.exit_fill_id ? ` · fill ${trade.exit_fill_id.slice(0, 8)}` : ''}</small></> : '—'}</td>
                  </> : <td>{formatIST(trade.entry_time)}<small className="trade-subtext">{formatMoney(trade.entry_price, trade.currency)}</small></td>}
                  <td className={trade.net_pnl === null ? '' : Number(trade.net_pnl) >= 0 ? 'positive' : 'negative'}>{trade.net_pnl === null ? '—' : formatMoney(trade.net_pnl, trade.currency)}{trade.net_pnl !== null && trade.fees_estimated && <small className="trade-subtext" title="Dhan has not supplied the charges yet; this uses the app's own fee schedule">est.</small>}</td>
                  <td>{trade.fees === null ? '—' : formatMoney(trade.fees, trade.currency)}{trade.fees !== null && trade.fees_estimated && <small className="trade-subtext" title="Dhan has not supplied the charges yet; this uses the app's own fee schedule (unverified rates)">est.</small>}</td>
                  <td className="journal-annotation-cell"><InlineAnnotation field="strategy" value={trade.strategy ?? ''} placeholder="Add strategy" options={strategies} onSave={(value) => saveAnnotation(trade, 'strategy', value)} /></td>
                  <td className="journal-annotation-cell"><InlineAnnotation field="setup" value={trade.setup ?? ''} placeholder="Add setup" options={setups} onSave={(value) => saveAnnotation(trade, 'setup', value)} /></td>
                  <td className="journal-annotation-cell journal-note-cell"><InlineAnnotation field="notes" value={trade.notes ?? ''} placeholder="Add note" onSave={(value) => saveAnnotation(trade, 'notes', value)} /></td>
                  <td className="journal-annotation-cell journal-tags-cell"><InlineAnnotation field="tags" value={trade.tags.join(', ')} placeholder="Add tags" options={annotationOptions.tags} onSave={(value) => saveAnnotation(trade, 'tags', value)} /></td>
                  <td>{trade.source === 'dhan' ? 'Dhan' : trade.source === 'dhan_csv' ? 'Dhan CSV' : 'Manual'}</td>
                  {journalView === 'trades'
                    ? <td>{trade.position_status === 'expired_outcome_unknown' ? 'Expired · outcome unknown' : trade.position_status === 'open' ? 'Open' : 'Closed'}</td>
                    : <td>{trade.match_state === 'open lot' ? 'Open lot' : trade.match_state ?? 'unmatched'}</td>}
                  <td className="journal-row-actions">
                    {trade.source === 'manual' && <button className="icon-button" type="button" onClick={() => {
                      startEditingTrade(trade);
                      setEntryOpen(true);
                    }} aria-label={`Edit ${trade.instrument} trade`}><Pencil size={14} /></button>}
                    {trade.source === 'manual' && <button className="icon-button" type="button" onClick={() => void removeJournalTrade(trade.id)} aria-label={`Delete ${trade.instrument} trade`}><Trash2 size={14} /></button>}
                    {trade.source !== 'manual' && <small>Broker · annotations only</small>}
                  </td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        )}
      </section>

      {(entryOpen || editingTrade) && (
        <section className="entry-section journal-entry-panel" aria-label={editingTrade ? 'Edit trade' : 'Add trade'}>
          <div className="section-heading">
            <div><p className="eyebrow">{editingTrade ? 'EDIT TRADE' : 'QUICK ENTRY'}</p><h2>{editingTrade ? `Edit ${editingTrade.instrument}` : 'Log a trade'}</h2></div>
            <button className="icon-button" type="button" aria-label="Close trade form" onClick={() => {
              cancelEditingTrade();
              setEntryOpen(false);
              setJournalHasExit(false);
            }}><X size={16} /></button>
          </div>
          <form key={editingTrade?.id ?? 'new-trade'} className="form-stack journal-form" onSubmit={submitJournalTrade}>
            <label>Market<select name="asset_class" value={journalAssetClass} onChange={(event) => setJournalAssetClass(event.target.value)}><option value="equity">Equity</option><option value="future">Future</option><option value="option">Option</option></select></label>
            <label>Currency<select name="currency" defaultValue={editingTrade?.currency ?? 'INR'}><option value="INR">INR</option><option value="USD">USD</option></select></label>
            <label>Instrument<input name="instrument" placeholder="Symbol or contract" maxLength={64} defaultValue={editingTrade?.instrument ?? ''} required /></label>
            <label>Side<select name="side" defaultValue={editingTrade?.side ?? 'long'}><option value="long">Long</option><option value="short">Short</option></select></label>
            <label>Quantity<input name="quantity" type="number" min="0.00000001" step="0.00000001" defaultValue={editingTrade?.quantity ?? ''} required /></label>
            <label>Multiplier<input name="multiplier" type="number" min="0.00000001" step="0.00000001" defaultValue={editingTrade?.multiplier ?? '1'} required /></label>
            <label>Entry price<input name="entry_price" type="number" min="0.00000001" step="0.00000001" defaultValue={editingTrade?.entry_price ?? ''} required /></label>
            <label>Entry time<input name="entry_time" type="datetime-local" defaultValue={localDateTime(editingTrade?.entry_time) || new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 16)} required /></label>
            {journalHasExit && <>
              <label>Exit price<input name="exit_price" type="number" min="0.00000001" step="0.00000001" defaultValue={editingTrade?.exit_price ?? ''} required /></label>
              <label>Exit time<input name="exit_time" type="datetime-local" defaultValue={localDateTime(editingTrade?.exit_time)} required /></label>
            </>}
            {journalAssetClass === 'option' && <>
              <label>Option type<select name="option_type" defaultValue={editingTrade?.option_type ?? 'call'}><option value="call">Call</option><option value="put">Put</option></select></label>
              <label>Strike<input name="strike" type="number" min="0.00000001" step="0.00000001" defaultValue={editingTrade?.strike ?? ''} required /></label>
              <label>Expiry<input name="expiry" type="date" defaultValue={editingTrade?.expiry?.slice(0, 10) ?? ''} required /></label>
            </>}
            <label>Fees paid<input name="fees" type="number" min="0" step="0.01" defaultValue={editingTrade?.fees ?? '0.00'} required /></label>
            <label>Planned risk<input name="planned_risk" type="number" min="0.01" step="0.01" defaultValue={editingTrade?.planned_risk ?? ''} /></label>
            <label>Strategy<input name="strategy" maxLength={100} defaultValue={editingTrade?.strategy ?? ''} /></label>
            <label>Setup<input name="setup" maxLength={100} defaultValue={editingTrade?.setup ?? ''} /></label>
            <label>Tags<input name="tags" placeholder="patient, breakout" defaultValue={editingTrade?.tags.join(', ') ?? ''} /></label>
            <label className="journal-form-notes">Notes<textarea name="notes" maxLength={4000} defaultValue={editingTrade?.notes ?? ''} rows={3} /></label>
            <label className="checkbox-line journal-form-closed"><input type="checkbox" checked={journalHasExit} onChange={(event) => setJournalHasExit(event.target.checked)} /> Trade is closed</label>
            <button className="primary-button journal-save-button" type="submit"><Plus size={15} /> {editingTrade ? 'Update trade' : 'Save trade'}</button>
          </form>
        </section>
      )}
    </div>
  );
}

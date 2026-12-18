import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  CandlestickSeries, CrosshairMode, HistogramSeries, LineSeries, LineStyle, createChart,
  type IChartApi, type IPrimitivePaneRenderer, type IPrimitivePaneView, type IPriceLine, type ISeriesApi, type ISeriesPrimitive,
  type ISeriesPrimitiveAxisView, type Time, type UTCTimestamp,
} from 'lightweight-charts';
import { apiRequest } from '../../api';
import type { BuildUp, ChartData, Detail, OptionWalls, Signals, Strike, Tf, Zone } from './types';
import { BUILD_UP_LABEL, cssVar, groupIN, istTime, num, reducedMotion } from './types';
import { useFrameLoop, useThemeTick } from './motion';

/* The zone chart, on TradingView Lightweight Charts so it pans and zooms natively. Candles, VWAP and volume are chart series;
 * the markings (zone band, order block box and lines, option walls, volume at price, max pain, writers' range, the dotted trail
 * and the labels) are a series primitive, so the chart paints them in its own pass, in the same frame as the candles, and they
 * cannot lag or drift while you drag, zoom, rescale or resize. Every figure comes from the backend; nothing here is estimated,
 * and a missing input is simply not drawn. */

type Dir = 'bullish' | 'bearish';
type Layer = 'ob' | 'walls' | 'pain' | 'prof' | 'vwap' | 'fut';
const TFS: { tf: Tf; label: string; mins: number }[] = [
  { tf: '5m', label: '5 min', mins: 5 }, { tf: '15m', label: '15 min', mins: 15 }, { tf: '1h', label: '1 hour', mins: 60 }, { tf: '1d', label: '1 day', mins: 0 },
];
const LAYERS: { key: Layer; label: string; fno?: boolean; cls: string }[] = [
  { key: 'ob', label: 'Order block and S/R', cls: 'ob' },
  { key: 'walls', label: 'Option OI walls', fno: true, cls: 'walls' },
  { key: 'pain', label: "Max pain and writers' range", fno: true, cls: 'pain' },
  { key: 'prof', label: 'Volume at price', cls: 'prof' },
  { key: 'vwap', label: 'VWAP and anchored VWAP', cls: 'vwap' },
  { key: 'fut', label: 'Futures build-up', fno: true, cls: 'fut' },
];
const INTRO_MS = 900;
const clamp = (x: number, a: number, b: number) => Math.max(a, Math.min(b, x));
const ease = (q: number) => 1 - Math.pow(1 - clamp(q, 0, 1), 3);
const secs = (iso: string) => Math.floor(Date.parse(iso) / 1000) as UTCTimestamp;

/** Colour with an alpha for canvas fills; reads rgb(), rgba() and #rrggbb (all the theme tokens use one of these). */
function alpha(c: string, a: number): string {
  const m = c.match(/[\d.]+/g);
  if (c.startsWith('#') && (c.length === 7 || c.length === 4)) {
    const h = c.length === 4 ? c.slice(1).split('').map((x) => x + x).join('') : c.slice(1);
    return `rgba(${parseInt(h.slice(0, 2), 16)},${parseInt(h.slice(2, 4), 16)},${parseInt(h.slice(4, 6), 16)},${a})`;
  }
  return m && m.length >= 3 ? `rgba(${m[0]},${m[1]},${m[2]},${a})` : c;
}
function roundRect(c: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number) {
  const q = Math.max(0, Math.min(r, h / 2, w / 2));
  c.beginPath(); c.moveTo(x + q, y); c.arcTo(x + w, y, x + w, y + h, q); c.arcTo(x + w, y + h, x, y + h, q); c.arcTo(x, y + h, x, y, q); c.arcTo(x, y, x + w, y, q); c.closePath();
}
const kfmt = (v: number) => { const a = Math.abs(v); return a >= 1e7 ? `${(a / 1e7).toFixed(2)}Cr` : a >= 1e5 ? `${(a / 1e5).toFixed(1)}L` : a >= 1000 ? `${(a / 1000).toFixed(1)}K` : String(Math.round(a)); };
const signedK = (v: number | null) => (v === null ? '—' : `${v >= 0 ? '+' : '−'}${kfmt(v)}`);

/** Which candle of this candle size holds an IST timestamp (the zone's own candle, the impulse candle); mins 0 means daily
 * candles. -1 when it is not on this chart. */
function candleAt(times: number[], iso: string | null | undefined, mins: number): number {
  if (!iso || !times.length) return -1;
  const t = Date.parse(iso) / 1000, span = mins ? mins * 60 : 86400;
  for (let i = times.length - 1; i >= 0; i -= 1) if (times[i] <= t) return t < times[i] + span ? i : -1;
  return -1;
}

type Layer2 = 'under' | 'over';
type Paint = (c: CanvasRenderingContext2D, W: number, Hp: number, layer: Layer2) => void;
type Target = Parameters<IPrimitivePaneRenderer['draw']>[0];
/** The markings as one series primitive: an 'under' view painted below the candles and an 'over' view above them, plus the
 * price-axis tags of the order block lines. The chart calls these in its own paint, so they always match the candles. */
function makeOverlay(paint: { current: Paint }, axis: { current: ISeriesPrimitiveAxisView[] }) {
  let req: (() => void) | null = null;
  const view = (layer: Layer2): IPrimitivePaneView => ({
    zOrder: () => (layer === 'under' ? 'bottom' : 'top'),
    renderer: () => ({
      draw: (target: Target) => target.useMediaCoordinateSpace(({ context, mediaSize }) => {
        context.save();
        try { paint.current(context, mediaSize.width, mediaSize.height, layer); } catch { /* a drawing fault must never stop the candles */ }
        context.restore();
      }),
    }),
  });
  const views = [view('under'), view('over')];
  const prim: ISeriesPrimitive<Time> = { attached: (p) => { req = p.requestUpdate; }, detached: () => { req = null; }, paneViews: () => views, priceAxisViews: () => axis.current };
  return { prim, update: () => { req?.(); } };
}
type Seg = { price: number; title: string; color: string; dash: number[]; width: number };

type Palette = Record<'ink' | 'mute' | 'faint' | 'line' | 'up' | 'dn' | 'card' | 'warn' | 'beam' | 'vwap', string>;
function palette(el: Element | null): Palette {
  const v = (n: string, f: string) => cssVar(n, el) || f;
  return {
    ink: v('--text', 'rgb(230,234,238)'), mute: v('--text-muted', 'rgb(160,173,186)'), faint: v('--text-faint', 'rgb(110,120,130)'), line: v('--border', 'rgb(35,42,50)'),
    up: v('--positive', 'rgb(25,211,138)'), dn: v('--negative', 'rgb(255,81,96)'), card: v('--surface-1', 'rgb(18,23,29)'), warn: v('--caution', 'rgb(245,165,36)'),
    beam: v('--link', 'rgb(106,169,255)'), vwap: v('--caution-bright', 'rgb(247,185,85)'),
  };
}

type Built = {
  key: string; n: number; times: number[];
  c: { time: Time; open: number; high: number; low: number; close: number; color?: string; wickColor?: string; borderColor?: string }[];
  v: { time: Time; value: number; color?: string }[];
  a: ({ time: Time; value: number } | { time: Time })[];
  vol: { time: Time; value: number; color: string }[];
};

const LIVE_CHART_MS = 5_000;

/** The candle still forming, drawn faded after the finished ones. It is never in the VWAP lines, the volume bars or the zones. */
function formingBar(data: ChartData, times: number[], p: Palette): Built['c'] {
  const f = data.forming;
  if (!f) return [];
  const t = secs(f.t);
  if (times.length && t <= times[times.length - 1]) return [];
  const col = alpha(num(f.c) >= num(f.o) ? p.up : p.dn, 0.45);
  return [{ time: t as Time, open: num(f.o), high: num(f.h), low: num(f.l), close: num(f.c), color: col, wickColor: col, borderColor: col }];
}

export function ZoneLiveChart({ detail, direction, signals, builtAt, live = false }: { detail: Detail; direction: Dir; signals: Signals | null; builtAt?: string; live?: boolean }) {
  const [tf, setTf] = useState<Tf>('5m');
  const [layers, setLayers] = useState<Record<Layer, boolean>>({ ob: true, walls: true, pain: true, prof: true, vwap: true, fut: true });
  const [data, setData] = useState<ChartData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const boxRef = useRef<HTMLDivElement | null>(null);
  const lwRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const paintRef = useRef<Paint>(() => undefined);
  const axisRef = useRef<ISeriesPrimitiveAxisView[]>([]);
  const segsRef = useRef<Seg[]>([]);
  const overlay = useRef<ReturnType<typeof makeOverlay> | null>(null);
  const theme = useThemeTick();
  const palRef = useRef<Palette | null>(null);
  const ser = useRef<{ c?: ISeriesApi<'Candlestick'>; v?: ISeriesApi<'Line'>; a?: ISeriesApi<'Line'>; vol?: ISeriesApi<'Histogram'> }>({});
  const lines = useRef<IPriceLine[]>([]);
  const st = useRef({ t0: 0, fresh: true, shown: 0, intro: null as null | { t0: number; from: number }, hx: null as number | null, hy: null as number | null, li: null as number | null, built: null as Built | null });
  const zone: Zone | undefined = detail.live_zones[direction];
  const fno = detail.fno;
  const chain: OptionWalls | null = signals ? signals.options : null;
  const tfMins = TFS.find((x) => x.tf === tf)?.mins ?? 5;
  const bull = direction === 'bullish';

  useEffect(() => {
    let live = true;
    setError(null);
    apiRequest<ChartData>(`/zone-board/stocks/${encodeURIComponent(detail.symbol)}/chart?tf=${tf}&direction=${direction}`)
      .then((d) => { if (live) setData(d); })
      .catch((e: unknown) => { if (live) { setData(null); setError(e instanceof Error && e.message ? e.message : 'The chart data could not be loaded.'); } });
    return () => { live = false; };
  }, [detail.symbol, tf, direction, builtAt]);

  // while the session is live, the intraday chart is read again every few seconds, so a finished minute and the forming candle show without waiting for
  // the next board build; a failed read keeps the chart as it is
  useEffect(() => {
    if (!live || tf === '1d') return undefined;
    let on = true, busy = false;
    const id = window.setInterval(() => {
      if (busy || (typeof document !== 'undefined' && document.hidden)) return;
      busy = true;
      apiRequest<ChartData>(`/zone-board/stocks/${encodeURIComponent(detail.symbol)}/chart?tf=${tf}&direction=${direction}`)
        .then((d) => { if (on) setData(d); })
        .catch(() => undefined)
        .finally(() => { busy = false; });
    }, LIVE_CHART_MS);
    return () => { on = false; window.clearInterval(id); };
  }, [live, detail.symbol, tf, direction]);

  // one chart per mounted component
  useEffect(() => {
    const el = lwRef.current;
    if (!el) return undefined;
    let chart: IChartApi;
    try {
      const p = palette(boxRef.current);
      chart = createChart(el, {
        autoSize: true,
        layout: { background: { color: 'transparent' }, textColor: p.mute, fontFamily: 'IBM Plex Mono, monospace', fontSize: 11, attributionLogo: false },
        grid: { vertLines: { color: alpha(p.line, 0.6) }, horzLines: { color: alpha(p.line, 0.6) } },
        rightPriceScale: { borderColor: p.line, scaleMargins: { top: 0.07, bottom: 0.2 }, minimumWidth: 78 },
        timeScale: { borderColor: p.line, timeVisible: true, secondsVisible: false, rightOffset: 12, barSpacing: 9, minBarSpacing: 2, shiftVisibleRangeOnNewBar: false },
        crosshair: { mode: CrosshairMode.Normal, vertLine: { color: p.mute, labelBackgroundColor: p.card }, horzLine: { color: p.mute, labelBackgroundColor: p.card } },
        handleScroll: { vertTouchDrag: false },
        localization: { priceFormatter: (v: number) => v.toFixed(2) },
      });
    } catch {
      setFailed(true);
      return undefined;
    }
    chartRef.current = chart;
    const p = palette(boxRef.current);
    ser.current.c = chart.addSeries(CandlestickSeries, { upColor: p.up, downColor: p.dn, wickUpColor: p.up, wickDownColor: p.dn, borderVisible: false, priceLineStyle: LineStyle.Dotted });
    ser.current.v = chart.addSeries(LineSeries, { color: p.vwap, lineWidth: 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
    ser.current.a = chart.addSeries(LineSeries, { color: p.beam, lineWidth: 2, lineStyle: LineStyle.Dashed, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
    ser.current.vol = chart.addSeries(HistogramSeries, { priceScaleId: 'vol', priceFormat: { type: 'volume' }, lastValueVisible: false, priceLineVisible: false });
    chart.priceScale('vol').applyOptions({ scaleMargins: { top: 0.84, bottom: 0 } });
    const ov = makeOverlay(paintRef, axisRef);
    ser.current.c.attachPrimitive(ov.prim);
    overlay.current = ov;
    // the hover card and the OHLC line follow the crosshair; the chart repaints the markings itself for every pan, zoom and resize
    chart.subscribeCrosshairMove((q) => {
      const s = st.current;
      if (q.point && q.logical !== undefined && q.logical !== null) { s.hx = q.point.x; s.hy = q.point.y; s.li = Math.round(q.logical); } else { s.hx = s.hy = s.li = null; }
      ov.update();
    });
    return () => { chart.remove(); chartRef.current = null; ser.current = {}; lines.current = []; overlay.current = null; };
  }, []);

  // colours are read from the theme once, and again only when the theme changes
  useEffect(() => {
    const p = palette(boxRef.current);
    palRef.current = p;
    const chart = chartRef.current, S = ser.current;
    chart?.applyOptions({ layout: { textColor: p.mute }, grid: { vertLines: { color: alpha(p.line, 0.6) }, horzLines: { color: alpha(p.line, 0.6) } }, rightPriceScale: { borderColor: p.line }, timeScale: { borderColor: p.line } });
    S.c?.applyOptions({ upColor: p.up, downColor: p.dn, wickUpColor: p.up, wickDownColor: p.dn });
    S.v?.applyOptions({ color: p.vwap }); S.a?.applyOptions({ color: p.beam });
    overlay.current?.update();
  }, [theme]);

  const built: Built | null = useMemo(() => {
    if (!data || !data.candles.length) return null;
    const p = palette(boxRef.current);
    const fc: Record<BuildUp, string> = { LB: alpha(p.up, 0.85), SC: alpha(p.up, 0.45), SB: alpha(p.dn, 0.85), LU: alpha(p.dn, 0.45) };
    const times = data.candles.map((b) => secs(b.t));
    const day = (i: number) => new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Kolkata' }).format(new Date(times[i] * 1000));
    const showFut = layers.fut && fno;
    return {
      key: `${data.symbol}:${data.tf}`, n: times.length, times,
      c: [...data.candles.map((b, i) => ({ time: times[i] as Time, open: num(b.o), high: num(b.h), low: num(b.l), close: num(b.c) })), ...formingBar(data, times, p)],
      v: layers.vwap ? data.vwap.map((v, i) => (v === null ? { time: times[i] as Time, value: NaN } : { time: times[i] as Time, value: num(v), ...(i > 0 && tf !== '1d' && day(i) !== day(i - 1) ? { color: 'transparent' } : {}) })).filter((x) => !Number.isNaN(x.value)) : [],
      a: layers.vwap ? data.anchored_vwap.map((v, i) => (v === null ? { time: times[i] as Time } : { time: times[i] as Time, value: num(v) })) : [],
      vol: data.candles.map((b, i) => {
        const bu = data.build_up[i];
        return { time: times[i] as Time, value: b.v, color: showFut && bu ? fc[bu] : alpha(num(b.c) >= num(b.o) ? p.up : p.dn, 0.35) };
      }),
    };
  }, [data, layers.vwap, layers.fut, fno, tf]);

  // push the data, price lines and the intro
  useEffect(() => {
    const chart = chartRef.current, S = ser.current, s = st.current;
    if (!chart || !S.c || !S.v || !S.a || !S.vol) return;
    if (!built) { S.c.setData([]); S.v.setData([]); S.a.setData([]); S.vol.setData([]); s.built = null; return; }
    const same = s.built?.key === built.key;
    const keep = same ? chart.timeScale().getVisibleLogicalRange() : null;
    s.built = built;
    const n = built.n, w = boxRef.current?.clientWidth ?? 800, from = Math.max(0, n - Math.min(n, w < 640 ? 45 : 90));
    while (lines.current.length) S.c.removePriceLine(lines.current.pop() as IPriceLine);
    const p = palRef.current ?? palette(boxRef.current);
    // OB, Inv, R and S start at the order block candle and run right, as on Tredye; the primitive draws them and tags the axis
    const segs: Seg[] = [];
    const seg = (price: string | null | undefined, title: string, color: string, dash: number[], width = 1) => { if (price !== null && price !== undefined) segs.push({ price: num(price), title, color, dash, width }); };
    if (layers.ob && zone) {
      seg(bull ? zone.hi : zone.lo, 'OB', p.ink, [], 1.4);
      seg(zone.invalidation, 'Inv', p.mute, [6, 4]);
      const [r1, r2] = detail.levels.resistance, [s1, s2] = detail.levels.support;
      seg(r1?.price, 'R1', p.warn, [1, 5], 2); seg(r2?.price, 'R2', p.warn, [1, 5], 2);
      seg(s1?.price, 'S1', p.warn, [1, 5], 2); seg(s2?.price, 'S2', p.warn, [1, 5], 2);
    }
    segsRef.current = segs;
    axisRef.current = segs.map((q): ISeriesPrimitiveAxisView => ({
      coordinate: () => S.c?.priceToCoordinate(q.price) ?? -1000,
      text: () => q.price.toFixed(2),
      textColor: () => (palRef.current ?? p).card,
      backColor: () => q.color,
      visible: () => (S.c?.priceToCoordinate(q.price) ?? null) !== null,
    }));
    if (layers.pain && chain && chain.available && chain.max_pain !== null && chain.max_pain !== undefined) {
      lines.current.push(S.c.createPriceLine({ price: num(chain.max_pain), title: '', color: p.beam, lineStyle: LineStyle.Dashed, lineWidth: 1, axisLabelVisible: false }));
    }
    const intro = !same && !reducedMotion();
    if (intro) {
      const seed = Math.min(n, from + 4);
      s.shown = seed; s.intro = { t0: performance.now(), from };
      S.c.setData(built.c.slice(0, seed)); S.v.setData(built.v.filter((x) => (x.time as number) <= built.times[seed - 1]));
      S.a.setData(built.a.slice(0, seed)); S.vol.setData(built.vol.slice(0, seed));
    } else {
      s.intro = null; s.shown = n;
      S.c.setData(built.c); S.v.setData(built.v); S.a.setData(built.a); S.vol.setData(built.vol);
    }
    if (keep) chart.timeScale().setVisibleLogicalRange(keep); else chart.timeScale().setVisibleLogicalRange({ from, to: n + 12 });
    if (!same) { s.fresh = true; s.t0 = performance.now(); }
    overlay.current?.update();
  }, [built, layers.ob, layers.pain, zone, bull, chain, detail.levels]);

  const tickFmt = useCallback((t: Time) => {
    const d = new Date((t as number) * 1000);
    return tf === '1d' ? new Intl.DateTimeFormat('en-GB', { day: '2-digit', month: 'short', timeZone: 'Asia/Kolkata' }).format(d) : istTime(d.toISOString());
  }, [tf]);
  useEffect(() => {
    chartRef.current?.applyOptions({
      timeScale: { tickMarkFormatter: tickFmt },
      localization: { timeFormatter: (t: Time) => new Intl.DateTimeFormat('en-GB', { day: '2-digit', month: 'short', ...(tf === '1d' ? {} : { hour: '2-digit', minute: '2-digit', hour12: false }), timeZone: 'Asia/Kolkata' }).format(new Date((t as number) * 1000)) },
    });
  }, [tickFmt, tf]);

  // each frame while the chart is on screen: stream the intro candles in, then ask the chart to repaint the moving markings
  const tick = (t: number) => {
    const S = ser.current, s = st.current, b = s.built;
    if (b && s.intro && S.c) {
      if (s.fresh) { s.fresh = false; s.t0 = t; s.intro.t0 = t; }
      const n0 = b.n, q = clamp((t - s.intro.t0) / INTRO_MS, 0, 1), want = s.intro.from + Math.floor(ease(q) * (n0 - s.intro.from));
      while (s.shown < want) { const i = s.shown; S.c.update(b.c[i]); const vv = b.v.find((z) => z.time === b.c[i].time); if (vv && S.v) S.v.update(vv); if (S.a) S.a.update(b.a[i]); if (S.vol) S.vol.update(b.vol[i]); s.shown += 1; }
      if (q >= 1) { s.intro = null; if (b.c.length > n0) S.c.update(b.c[n0]); }   // the forming candle, after the intro
    }
    overlay.current?.update();
  };
  useFrameLoop(boxRef, tick, !failed);

  // the markings, painted by the chart inside its own pass: 'under' below the candles, 'over' above them, in pane coordinates
  paintRef.current = (ctx, W, Hp, layer) => {
    const chart = chartRef.current, S = ser.current, s = st.current, box = boxRef.current, b = s.built;
    if (!chart || !S.c || !box || !b || !W || !Hp) return;
    const t = performance.now();
    if (s.fresh) { s.fresh = false; s.t0 = t; if (s.intro) s.intro.t0 = t; }
    const under = layer === 'under', u = ctx, x = ctx;
    const W0 = box.clientWidth;
    const n = b.n;
    const rm = reducedMotion();
    const el = rm ? 9 : (t - s.t0) / 1000, tt = rm ? 0 : t;
    const fadeIn = (a: number, d: number) => ease((el - a) / d);
    const fo = fadeIn(0.7, 0.6);
    const ts = chart.timeScale();
    const mainB = Hp * 0.8;
    const Y = (v: number): number | null => S.c?.priceToCoordinate(v) ?? null;
    const YV = (y: number) => S.c?.coordinateToPrice(y) ?? null;
    const X = (i: number): number | null => ts.logicalToCoordinate(i as never);
    const bw = Math.max(1, ts.options().barSpacing);
    const p = palRef.current ?? palette(box);
    const narrow = W0 < 640;
    const lo = YV(mainB), hi = YV(0);
    if (lo === null || hi === null) return;
    const inR = (v: number | null | undefined) => v !== null && v !== undefined && !Number.isNaN(v) && v >= lo && v <= hi;
    const shown = s.shown, last = b.c[Math.max(0, shown - 1)], lastX = X(shown - 1), lastY = Y(last.close);
    const ch = chain && chain.available && fno ? chain : null;
    const strikes = ch ? ch.strikes.map((q) => ({ ...q, K: num(q.strike) })) : [];
    const mx = Math.max(1, ...strikes.map((q) => Math.max(q.call_oi ?? 0, q.put_oi ?? 0, q.call_prev_oi ?? 0, q.put_prev_oi ?? 0)));
    const maxL = Math.min(W * (narrow ? 0.5 : 0.38), 460);
    const step = ch && ch.step ? num(ch.step) : 0;
    const stale = !!ch?.stale;
    const callCol = stale ? p.faint : p.dn, putCol = stale ? p.faint : p.up;
    let hov: (Strike & { K: number }) | null = null;
    if (ch && layers.walls && s.hy !== null && s.hx !== null && s.hy < mainB && s.hx < W && step > 0) {
      const at = YV(s.hy);
      if (at !== null) {
        const k = strikes.reduce<(Strike & { K: number }) | null>((m, q) => (m === null || Math.abs(q.K - at) < Math.abs(m.K - at) ? q : m), null);
        const yk = k ? Y(k.K) : null, y2 = k ? Y(k.K + step) : null;
        if (k && yk !== null && y2 !== null && Math.abs(yk - s.hy) <= Math.max(7, Math.abs(yk - y2) / 2)) hov = k;
      }
    }
    const big = ch ? [ch.put_wall, ch.call_wall, ch.put_wall_2, ch.call_wall_2].filter((z): z is string => !!z).map(num) : [];
    const wallLen = (K: number) => { const q = strikes.find((z) => z.K === K); return q ? (Math.max(q.call_oi ?? 0, q.put_oi ?? 0) / mx) * maxL : 0; };

    // the zone's own candle anchors the band, the box and the order block lines on every candle size; when that candle is older
    // than the loaded history they start at the first candle, so they still move with the chart and never sit on the screen edge
    const obIdx = zone ? candleAt(b.times, zone.zone_time, tfMins) : -1;
    const obX = obIdx >= 0 ? X(obIdx) : null;
    const anchorX = zone ? X(obIdx >= 0 ? obIdx : 0) : null;
    const segX = anchorX === null ? 0 : anchorX - bw * 0.6;
    const prof = detail.profile;
    const pocY = layers.prof && prof ? Y(num(prof.poc_price)) : null;

    /* ---- under the candles ---- */
    if (under) {
    if (ch && layers.pain && ch.call_wall && ch.put_wall) {
      const a = Y(num(ch.call_wall)), z = Y(num(ch.put_wall));
      if (a !== null && z !== null) { u.globalAlpha = 0.07 * fo; u.fillStyle = p.beam; u.fillRect(0, a, W, z - a); u.globalAlpha = 1; }
    }
    if (zone) {
      const zt = Y(num(zone.hi)), zb = Y(num(zone.lo));
      if (zt !== null && zb !== null && anchorX !== null) {
        const zx = segX;
        u.fillStyle = bull ? p.up : p.dn; u.globalAlpha = (layers.ob ? 0.14 : 0.08) * Math.max(fo, 0.3);
        u.fillRect(zx, zt, (W - zx) * (layers.ob ? fo : 1), zb - zt); u.globalAlpha = 1;
      }
    }
    // the session's volume at price, from the backend profile (1-minute bars)
    if (layers.prof && prof) {
      const plo = num(prof.low), pst = num(prof.step), tot = prof.up.map((v, i) => v + prof.down[i]), pm = Math.max(1, ...tot), pw = narrow ? 56 : Math.min(130, W * 0.13), g = fadeIn(0.4, 0.8);
      tot.forEach((v, i) => {
        const y1 = Y(plo + (i + 1) * pst), y0 = Y(plo + i * pst);
        if (y1 === null || y0 === null) return;
        const wUp = (prof.up[i] / pm) * pw * g, wDn = (prof.down[i] / pm) * pw * g, hgt = Math.max(1, y0 - y1 - 1);
        u.globalAlpha = i === prof.poc ? 0.75 : 0.3;
        u.fillStyle = p.up; u.fillRect(0, y1, wUp, hgt); u.fillStyle = p.dn; u.fillRect(wUp, y1, wDn, hgt);
      });
      if (pocY !== null) { u.globalAlpha = 0.8 * fo; u.strokeStyle = p.mute; u.setLineDash([2, 3]); u.lineWidth = 1; u.beginPath(); u.moveTo(0, pocY); u.lineTo(W, pocY); u.stroke(); u.setLineDash([]); }
      if (!narrow) {
        u.font = '10px IBM Plex Mono, monospace'; u.textAlign = 'left'; u.textBaseline = 'middle'; u.globalAlpha = fo;
        for (const i of prof.hvn ?? []) if (i !== prof.poc) { const y = Y(plo + (i + 0.5) * pst); if (y !== null) { u.fillStyle = p.mute; u.fillText('HVN', pw * g + 6, y); } }
        for (const i of prof.lvn ?? []) { const y = Y(plo + (i + 0.5) * pst); if (y !== null) { u.fillStyle = p.warn; u.fillText('LVN', 6, y); } }
      }
      u.globalAlpha = 1;
    }
    // option OI walls growing out of the price axis: puts above each strike, calls below; the outline is yesterday's OI
    if (ch && layers.walls && step > 0) {
      const hh = clamp(Math.abs((Y(lo) ?? 0) - (Y(lo + step) ?? 0)) * 0.34, 2.5, 8);
      const vis = strikes.filter((q) => inR(q.K)).sort((a, z) => Math.abs(a.K - last.close) - Math.abs(z.K - last.close));
      vis.forEach((q, r) => {
        const g = fadeIn(0.25 + r * 0.03, 0.8), y = Y(q.K);
        if (g <= 0 || y === null) return;
        const isBig = big.includes(q.K), a = hov ? (hov === q ? 1 : 0.3) : isBig ? 0.9 : 0.55;
        for (const [v, pv, col, yy] of [[q.put_oi, q.put_prev_oi, putCol, y - hh - 0.6], [q.call_oi, q.call_prev_oi, callCol, y + 0.6]] as [number | null, number | null, string, number][]) {
          if (v === null) continue;
          const Ln = (v / mx) * maxL * g, Lp = (Math.max(0, pv ?? 0) / mx) * maxL * g;
          if (pv !== null) { u.globalAlpha = a * 0.5; roundRect(u, W - Lp - 1, yy - 1, Lp + 1, hh + 2, hh); u.strokeStyle = col; u.lineWidth = 1; u.stroke(); }
          const gr = u.createLinearGradient(W - Ln, 0, W, 0); gr.addColorStop(0, alpha(col, 0.35)); gr.addColorStop(1, alpha(col, 0.95));
          u.globalAlpha = a; roundRect(u, W - Ln, yy, Ln, hh, hh); u.fillStyle = gr; u.fill();
          if (isBig && g >= 1 && !rm && !stale) {
            const ph = (tt / 1900 + q.K * 0.37) % 1, sx = W - Ln * ph, sg = u.createRadialGradient(sx, yy + hh / 2, 0, sx, yy + hh / 2, 16);
            sg.addColorStop(0, alpha(p.card, 0.9)); sg.addColorStop(1, alpha(p.card, 0)); u.fillStyle = sg; u.fillRect(sx - 16, yy - 1, 32, hh + 2);
          }
        }
        u.globalAlpha = 1;
      });
      if (hov) { const y = Y(hov.K); if (y !== null) { u.fillStyle = p.ink; u.globalAlpha = 0.06; u.fillRect(0, y - hh - 3, W, hh * 2 + 6); u.globalAlpha = 1; } }
    }
    return;
    }

    /* ---- above the candles ---- */
    // OB, Inv, R1/R2, S1/S2: from the order block candle to the price axis, with their names at the axis end
    if (segsRef.current.length) {
      x.font = '600 10.5px IBM Plex Mono, monospace'; x.textAlign = 'right'; x.textBaseline = 'bottom';
      for (const q of segsRef.current) {
        const y = Y(q.price);
        if (y === null || y < -2 || y > Hp + 2) continue;
        const x0 = clamp(segX, 0, W), g = fadeIn(0.8, 0.5);
        x.globalAlpha = g; x.strokeStyle = q.color; x.lineWidth = q.width; x.lineCap = q.dash.length && q.dash[0] <= 1 ? 'round' : 'butt'; x.setLineDash(q.dash);
        x.beginPath(); x.moveTo(x0, y); x.lineTo(x0 + (W - x0) * g, y); x.stroke(); x.setLineDash([]); x.lineCap = 'butt';
        x.fillStyle = q.color; x.fillText(q.title, W - 6, y - 2);
      }
      x.globalAlpha = 1;
    }
    // the order block box: the zone's own price range, on the candle that holds it, so it lines up with the band on every candle size
    if (layers.ob && zone && obIdx >= 0 && shown > obIdx && obX !== null) {
      const top = Y(num(zone.hi)), bot = Y(num(zone.lo)), q = fadeIn(0.9, 0.5);
      if (top !== null && bot !== null && q > 0) {
        const bx = obX - Math.max(bw * 0.7, 5), bxw = Math.max(bw * 1.4, 10), by = top - 3, bh = Math.max(6, bot - top + 6), per = 2 * (bxw + bh);
        x.setLineDash([per * q, per]); x.strokeStyle = p.ink; x.lineWidth = 1.6; x.strokeRect(bx, by, bxw, bh); x.setLineDash([]);
      }
    }
    // the dotted trail, as on Tredye: from the live candle it drops (or climbs) to the biggest option wall, with a ring at each end
    const tf2 = fadeIn(1.2, 0.9);
    if (shown === n && tf2 > 0 && lastX !== null && lastY !== null) {
      let v: number | null = null, col = bull ? p.up : p.dn;
      if (ch && layers.walls && !stale) {
        const pw = ch.put_wall ? num(ch.put_wall) : null, cw = ch.call_wall ? num(ch.call_wall) : null;
        const qp = strikes.find((z) => z.K === pw), qc = strikes.find((z) => z.K === cw);
        const usePut = inR(pw) && (!inR(cw) || (qp?.put_oi ?? 0) >= (qc?.call_oi ?? 0));
        v = usePut ? pw : inR(cw) ? cw : null; col = usePut ? p.up : p.dn;
      }
      if (v === null && layers.ob) { const lv = bull ? detail.levels.support[0] : detail.levels.resistance[0]; v = lv ? num(lv.price) : zone ? num(bull ? zone.hi : zone.lo) : null; }
      const ey = v !== null && inR(v) ? Y(v) : null;
      if (ey !== null) {
        const sx = lastX, sy = lastY, dir = Math.sign(ey - sy) || 1, ex = lastX + Math.max(22, bw * 3), c1x = ex, c1y = sy + (ey - sy) * 0.08 + dir * 14, pts: [number, number, number][] = [];
        let d = 0, px = sx, py = sy;
        for (let q = 0; q <= 1.0001; q += 0.01) { const qx = (1 - q) ** 2 * sx + 2 * (1 - q) * q * c1x + q * q * ex, qy = (1 - q) ** 2 * sy + 2 * (1 - q) * q * c1y + q * q * ey; d += Math.hypot(qx - px, qy - py); px = qx; py = qy; pts.push([qx, qy, d]); }
        let j = 0; x.fillStyle = col;
        for (let dd = 18; dd <= d * tf2; dd += 8) {
          while (j < pts.length - 1 && pts[j][2] < dd) j += 1;
          const f = dd / d, wv = 0.5 + 0.5 * Math.cos(2 * Math.PI * (dd / 64 - tt / 700));
          x.globalAlpha = (0.15 + 0.55 * f) * (0.45 + 0.55 * wv * wv); x.beginPath(); x.arc(pts[j][0], pts[j][1], 1.6 + 1.1 * f, 0, 6.283); x.fill();
        }
        const ph = (tt / 1800) % 1;
        x.strokeStyle = col; x.lineWidth = 1.2; x.globalAlpha = 0.35 * tf2; x.beginPath(); x.arc(sx, sy, 15, 0, 6.283); x.stroke();
        if (!rm) { x.globalAlpha = 0.25 * (1 - ph) * tf2; x.beginPath(); x.arc(sx, sy, 15 + ph * 10, 0, 6.283); x.stroke(); }
        if (tf2 >= 0.98) {
          x.globalAlpha = 1; x.lineWidth = 1.6; x.beginPath(); x.arc(ex, ey, 8, 0, 6.283); x.stroke(); x.beginPath(); x.arc(ex, ey, 2.6, 0, 6.283); x.fill();
          if (!rm) { x.globalAlpha = 0.5 * (1 - ph); x.beginPath(); x.arc(ex, ey, 8 + ph * 9, 0, 6.283); x.stroke(); }
        }
        x.globalAlpha = 1;
      }
    }
    // the last price pulses
    if (shown === n && lastX !== null && lastY !== null) {
      const ph = (tt / 1600) % 1, col = last.close >= last.open ? p.up : p.dn;
      x.fillStyle = col; x.beginPath(); x.arc(lastX, lastY, 3.5, 0, 6.283); x.fill();
      if (!rm) { x.strokeStyle = col; x.lineWidth = 1.5; x.globalAlpha = (1 - ph) * 0.7; x.beginPath(); x.arc(lastX, lastY, 4 + ph * 14, 0, 6.283); x.stroke(); x.globalAlpha = 1; }
    }
    // labels slide in, and step out of each other's way
    const placed: [number, number, number, number][] = [];
    const pill = (txt: string, col: string, px: number | null, py: number | null, al: 'left' | 'right' | 'center', a: number, tri = false) => {
      if (a <= 0 || px === null || py === null) return;
      x.font = '500 11.5px DM Sans, sans-serif';
      const w = x.measureText(txt).width + 28, h = 20;
      let bx = clamp(al === 'right' ? px - w : al === 'center' ? px - w / 2 : px, 2, W - w - 4), by = py - h / 2;
      for (let i = 0; i < 6; i += 1) {
        const hit = placed.find((r) => bx < r[0] + r[2] + 4 && bx + w + 4 > r[0] && by < r[1] + r[3] + 3 && by + h + 3 > r[1]);
        if (!hit) break;
        by = py >= hit[1] + hit[3] / 2 ? hit[1] + hit[3] + 3 : hit[1] - h - 3;
      }
      if (by < 2 || by + h > mainB) return;
      placed.push([bx, by, w, h]);
      x.save(); x.globalAlpha = a; x.translate((1 - a) * 10, 0);
      roundRect(x, bx, by, w, h, 10); x.fillStyle = p.card; x.fill(); x.strokeStyle = p.line; x.lineWidth = 1; x.stroke(); x.fillStyle = col; x.beginPath();
      if (tri) { x.moveTo(bx + 11, by + 5.5); x.lineTo(bx + 15.5, by + 13.5); x.lineTo(bx + 6.5, by + 13.5); } else x.arc(bx + 11, by + 10, 3.6, 0, 6.283);
      x.fill(); x.fillStyle = p.ink; x.textAlign = 'left'; x.textBaseline = 'middle'; x.fillText(txt, bx + 20, by + 10.5); x.restore();
    };
    const P: [string, string, number | null, number | null, 'left' | 'right' | 'center', boolean?][] = [];
    if (ch && layers.walls) {
      for (const [k, word, col, tri] of [[ch.call_wall, 'call', callCol, true], [ch.put_wall, 'put', putCol, false], [ch.put_wall_2, 'put', putCol, false], [ch.call_wall_2, 'call', callCol, true]] as [string | null, string, string, boolean][]) {
        if (k && inR(num(k))) P.push([`Big ${word} sellers @ ${groupIN(k)}`, col, W - wallLen(num(k)) - 8, Y(num(k)), 'right', tri]);
      }
    }
    if (ch && layers.pain) {
      if (ch.put_wall && ch.call_wall) P.push([`Expected range ${groupIN(ch.put_wall)} to ${groupIN(ch.call_wall)} (option writers)`, p.beam, W * 0.2, clamp((Y(num(ch.call_wall)) ?? 14) + 14, 14, mainB - 14), 'left']);
      if (ch.max_pain && inR(num(ch.max_pain))) P.push([`Max pain ${groupIN(ch.max_pain)}`, p.beam, W * 0.42, Y(num(ch.max_pain)), 'center']);
    }
    if (layers.prof && prof && pocY !== null) P.push([`POC (volume at price) ${groupIN(prof.poc_price)}`, p.mute, W * 0.28, pocY, 'left']);
    if (layers.ob && zone) {
      const impIdx = candleAt(b.times, zone.impulse_time, tfMins);
      if (impIdx >= 0 && impIdx < shown && zone.range_x_atr !== null) { const hy = Y(b.c[impIdx].high); P.push([`Impulse ${zone.range_x_atr}× ATR`, p.warn, X(impIdx), hy === null ? null : hy - 22, 'center']); }
      if (obX !== null) P.push([`Order block ${groupIN(zone.lo)} to ${groupIN(zone.hi)}`, p.ink, obX - 6, (Y(num(bull ? zone.lo : zone.hi)) ?? 0) + (bull ? 16 : -16), 'right']);
    }
    P.forEach((q, i) => pill(q[0], q[1], q[2], q[3], q[4], fadeIn(1 + i * 0.12, 0.45), q[5]));
    // a strike's call and put OI with today's change, on hover
    if (hov && s.hx !== null && s.hy !== null) {
      const rows: [string, number | null, number | null, string][] = [
        ['Calls', hov.call_oi, hov.call_oi !== null && hov.call_prev_oi !== null ? hov.call_oi - hov.call_prev_oi : null, callCol],
        ['Puts', hov.put_oi, hov.put_oi !== null && hov.put_prev_oi !== null ? hov.put_oi - hov.put_prev_oi : null, putCol],
      ];
      const cw = 168, chh = 66;
      let cx = s.hx + 16, cy = s.hy + 12;
      if (cx + cw > W) cx = s.hx - cw - 16;
      if (cy + chh > mainB) cy = s.hy - chh - 12;
      x.save(); x.shadowColor = 'rgba(0,0,0,.25)'; x.shadowBlur = 14; x.shadowOffsetY = 4; roundRect(x, cx, cy, cw, chh, 8); x.fillStyle = p.card; x.fill(); x.restore();
      roundRect(x, cx, cy, cw, chh, 8); x.strokeStyle = p.line; x.lineWidth = 1; x.stroke();
      x.fillStyle = p.ink; x.font = '600 12px DM Sans, sans-serif'; x.textAlign = 'left'; x.textBaseline = 'middle'; x.fillText(`Strike ${groupIN(hov.strike)}`, cx + 10, cy + 15);
      rows.forEach(([l, v, d, c], i) => {
        const yy = cy + 36 + i * 18;
        x.fillStyle = c; x.beginPath(); x.arc(cx + 13, yy, 3.2, 0, 6.283); x.fill();
        x.fillStyle = p.mute; x.font = '11px IBM Plex Mono, monospace'; x.textAlign = 'left'; x.fillText(l, cx + 22, yy);
        x.fillStyle = p.ink; x.textAlign = 'right'; x.fillText(v === null ? '—' : kfmt(v), cx + 104, yy);
        x.fillStyle = d === null ? p.mute : d >= 0 ? p.up : p.dn; x.fillText(signedK(d), cx + cw - 10, yy);
      });
    }
    // the candle under the cursor, or the last one
    const li = s.li !== null ? clamp(s.li, 0, shown - 1) : shown - 1, cb = b.c[li], raw = data?.candles[li];
    if (cb && raw) {
      const col = cb.close >= cb.open ? p.up : p.dn;
      const parts: [string, string][] = [[`${detail.symbol} · ${TFS.find((z) => z.tf === tf)?.label} · ${tickFmt(cb.time)}`, p.ink], [`O ${groupIN(raw.o)}`, col], [`H ${groupIN(raw.h)}`, col], [`L ${groupIN(raw.l)}`, col], [`C ${groupIN(raw.c)}`, col]];
      if (layers.vwap && data?.vwap[li]) parts.push([`VWAP ${groupIN(data.vwap[li])}`, p.vwap]);
      const bu = data?.build_up[li];
      if (fno && layers.fut && bu) parts.push([BUILD_UP_LABEL[bu], p.mute]);
      x.font = '12px IBM Plex Mono, monospace'; x.textAlign = 'left'; x.textBaseline = 'middle';
      if (narrow) { x.fillStyle = p.ink; x.fillText(`${parts[0][0]}  C ${groupIN(raw.c)}`, 8, 15.5); }
      else {
        const tw = parts.reduce((m, q) => m + x.measureText(q[0]).width + 12, 0);
        x.globalAlpha = 0.9; roundRect(x, 4, 4, Math.min(tw + 8, W - 8), 22, 6); x.fillStyle = p.card; x.fill(); x.globalAlpha = 1;
        let lx = 8; for (const [tx, c] of parts) { x.fillStyle = c; x.fillText(tx, lx, 15.5); lx += x.measureText(tx).width + 12; }
      }
    }
  };

  useEffect(() => { overlay.current?.update(); }, [layers, built, signals]);

  const zoom = (f: number) => {
    const ts = chartRef.current?.timeScale(), r = ts?.getVisibleLogicalRange();
    if (!ts || !r) return;
    const w = (r.to - r.from) * f;
    ts.setVisibleLogicalRange({ from: r.to - w, to: r.to });
  };
  const pan = (f: number) => {
    const ts = chartRef.current?.timeScale(), r = ts?.getVisibleLogicalRange();
    if (!ts || !r) return;
    const d = (r.to - r.from) * f;
    ts.setVisibleLogicalRange({ from: r.from + d, to: r.to + d });
  };
  const onKey = (e: React.KeyboardEvent<HTMLDivElement>) => {
    const act: Record<string, () => void> = { ArrowLeft: () => pan(-0.2), ArrowRight: () => pan(0.2), '+': () => zoom(1 / 1.35), '=': () => zoom(1 / 1.35), '-': () => zoom(1.35), '0': fit, Home: fit };
    const f = act[e.key];
    if (f) { e.preventDefault(); f(); }
  };
  const fit = () => {
    const b = st.current.built, ts = chartRef.current?.timeScale();
    if (!b || !ts) return;
    chartRef.current?.priceScale('right').applyOptions({ autoScale: true });
    ts.setVisibleLogicalRange({ from: Math.max(0, b.n - Math.min(b.n, (boxRef.current?.clientWidth ?? 800) < 640 ? 45 : 90)), to: b.n + 12 });
  };

  const tfLabel = TFS.find((z) => z.tf === tf)?.label ?? tf;
  const chainText = !fno ? `${detail.symbol} is not in F&O, so option walls, max pain and futures build-up don't apply.`
    : !chain ? 'Reading the option chain…'
    : !chain.available ? `Option walls: ${chain.note}`
    : `Option walls from the ${new Intl.DateTimeFormat('en-GB', { day: '2-digit', month: 'short', timeZone: 'Asia/Kolkata' }).format(new Date(`${chain.expiry}T00:00:00Z`))} expiry chain read at ${istTime(chain.captured_at)} IST${chain.stale ? ', older than 15 minutes, so they are greyed out' : ''}. Big put sellers ${groupIN(chain.put_wall)}, big call sellers ${groupIN(chain.call_wall)}, max pain ${groupIN(chain.max_pain)}, put/call OI ${chain.pcr ?? '—'}. Hover a strike for its call and put OI and today's change.`;
  const summary = data && data.candles.length
    ? `${detail.symbol} ${tfLabel} candles, ${data.candles.length} completed, last close ${groupIN(data.candles[data.candles.length - 1].c)}${zone ? `, ${direction} zone ${groupIN(zone.lo)} to ${groupIN(zone.hi)}` : ''}. Drag to pan, scroll or pinch to zoom; with the keyboard, the arrow keys pan, plus and minus zoom and 0 fits.`
    : `${detail.symbol} ${tfLabel} chart`;
  return (
    <div className="zb-lc">
      <div className="zb-lc-bar">
        <div className="zb-seg" role="group" aria-label="Candle size">
          {TFS.map((z) => <button key={z.tf} type="button" aria-pressed={tf === z.tf} onClick={() => setTf(z.tf)}>{z.label}</button>)}
        </div>
        <div className="zb-lc-zoom" role="group" aria-label="Zoom">
          <button type="button" onClick={() => pan(-0.2)} aria-label="Pan left">‹</button>
          <button type="button" onClick={() => pan(0.2)} aria-label="Pan right">›</button>
          <button type="button" onClick={() => zoom(1 / 1.35)} aria-label="Zoom in">+</button>
          <button type="button" onClick={() => zoom(1.35)} aria-label="Zoom out">−</button>
          <button type="button" onClick={fit}>Fit</button>
        </div>
      </div>
      <div className="zb-lc-layers" role="group" aria-label="Chart layers">
        {LAYERS.map((l) => {
          const off = !!l.fno && !fno;
          return <button key={l.key} type="button" className={`zb-ly ${l.cls}`} disabled={off} aria-pressed={layers[l.key] && !off} onClick={() => setLayers((v) => ({ ...v, [l.key]: !v[l.key] }))}><i aria-hidden="true" />{l.label}</button>;
        })}
      </div>
      <div className="zb-lc-box" ref={boxRef} onDoubleClick={fit} onKeyDown={onKey} tabIndex={0} role="group" aria-roledescription="chart" aria-label={summary}>
        <div ref={lwRef} className="zb-lc-lw" />
        {failed && <p className="zb-empty zb-lc-msg">The chart could not be drawn in this browser.</p>}
        {!failed && error && <p className="error-message zb-lc-msg" role="alert">{error}</p>}
        {!failed && !error && data && !data.candles.length && <p className="zb-empty zb-lc-msg">{data.note ?? 'No completed candles are stored for this candle size.'}</p>}
      </div>
      <p className="zb-lc-note">{chainText}</p>
      {fno && data?.build_up_note && <p className="zb-lc-note">Futures build-up: {data.build_up_note}</p>}
      {data?.anchor && <p className="zb-lc-note">Anchored VWAP (dashed): {data.anchor.rule.toLowerCase()}.</p>}
    </div>
  );
}

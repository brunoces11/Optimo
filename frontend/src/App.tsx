import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import BtcChart from './BtcChart';
import BacktestScreen from './BacktestScreen';
import OptionsPanel from './OptionsPanel';
import { candles, localCandles, DataChanged, optionCatalog, optionCandle, optionCandleEnd, optionProjection, type OptionInstrument, type OptionSummary, type OptionSession, type Page, type Resolution, type DrawingTool, type Drawing, type ChartCandle } from './api';
import { restoreOptionPoints, type OptionPoint, type OptionPointDraft } from './optionPoints';
import { mergeMinute, subscribeCandles } from './live';
import { useLayout } from './useLayout';
import { formatBtc } from './formatBtc';

const stamp = (timestamp: number, timeZone: string) => new Intl.DateTimeFormat('pt-BR', { timeZone, dateStyle: 'short', timeStyle: 'medium' }).format(new Date(timestamp * 1000));
const resolutionOptions: [Resolution, string][] = [['15M', '15m'], ['30M', '30m'], ['1H', '1h'], ['2H', '2h'], ['4H', '4h'], ['8H', '8h'], ['12H', '12h'], ['1D', '1d'], ['1W', '1w']];
const lineStyles: { value: Drawing['line_style']; label: string; dash?: string }[] = [
  { value: 'solid', label: 'Linha contínua' },
  { value: 'dashed', label: 'Linha tracejada', dash: '6 4' },
  { value: 'dotted', label: 'Linha pontilhada', dash: '2 3' },
  { value: 'long-dashed', label: 'Linha com tracejado longo', dash: '12 5' },
];
const drawingColors = ['#ff0000', '#ff8000', '#ffff00', '#80ff00', '#00ff00', '#00ff80', '#00ffff', '#0080ff', '#0000ff', '#8000ff', '#ff00ff', '#ff0080'];
const grayColors = ['#000000', '#333333', '#666666', '#999999', '#cccccc', '#ffffff'];
const drawingClipboardKind = 'optimo-drawings-v1';
const clipboardDrawing = (value: unknown): Drawing | null => {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
  const row = value as Record<string, unknown>;
  const anchor = (item: unknown): item is Drawing['first'] => {
    if (!item || typeof item !== 'object' || Array.isArray(item)) return false;
    const point = item as Record<string, unknown>;
    return typeof point.time === 'number' && Number.isSafeInteger(point.time) && typeof point.price === 'number' && Number.isFinite(point.price) && point.price > 0;
  };
  if (!['trend', 'horizontal', 'rectangle', 'fibonacci', 'polyline', 'polyline_price'].includes(String(row.tool))
    || !anchor(row.first) || !anchor(row.second) || typeof row.color !== 'string' || !/^#[0-9a-f]{6}$/i.test(row.color)
    || typeof row.opacity !== 'number' || !Number.isInteger(row.opacity) || row.opacity < 0 || row.opacity > 100
    || typeof row.line_width !== 'number' || ![0.5, 1, 2, 3, 4, 5, 6].includes(row.line_width)
    || !['solid', 'dashed', 'dotted', 'long-dashed'].includes(String(row.line_style))) return null;
  if (row.fibonacci_label_align !== undefined && row.fibonacci_label_align !== 'left' && row.fibonacci_label_align !== 'right') return null;
  const points = row.points;
  if (points != null && (!Array.isArray(points) || points.length < 2 || points.length > 1000 || !points.every(anchor))) return null;
  if (row.tool === 'polyline' || row.tool === 'polyline_price') {
    if (!Array.isArray(points) || points[0].time !== row.first.time || points[0].price !== row.first.price
      || points[points.length - 1].time !== row.second.time || points[points.length - 1].price !== row.second.price) return null;
  }
  return { id: crypto.randomUUID(), tool: row.tool as DrawingTool, first: { ...row.first }, second: { ...row.second },
    points: Array.isArray(points) ? points.map(point => ({ time: point.time, price: point.price })) : null,
    color: row.color, opacity: row.opacity, line_width: row.line_width, line_style: row.line_style as Drawing['line_style'],
    ...(row.fibonacci_label_align ? { fibonacci_label_align: row.fibonacci_label_align as 'left' | 'right' } : {}) };
};
const clipboardEditable = (target: EventTarget | null) => target instanceof window.Element
  && (Boolean(target.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"])')) || (target instanceof window.HTMLElement && target.isContentEditable));
const formatExpiry = (timestamp: number) => {
  const parts = new Intl.DateTimeFormat('pt-BR', { timeZone: 'UTC', day: 'numeric', month: 'short', year: '2-digit' }).formatToParts(new Date(timestamp));
  const part = (type: Intl.DateTimeFormatPartTypes) => parts.find(item => item.type === type)?.value ?? '';
  return `${part('day')} ${part('month').replace('.', '')} ${part('year')}`;
};
const formatOptionValue = (value: number | null | undefined, settlement: OptionInstrument['settlement_currency'] | undefined, btcUsd: number | null) => {
  if (value == null) return '—';
  if (settlement === 'USDC') return btcUsd ? formatBtc(value, btcUsd) : '—';
  return formatBtc(value);
};
type OptionSnapshot = { instruments: OptionInstrument[]; summaries: Record<string, OptionSummary>; btcUsdIndex: number | null };
const optionSessionKey = 'btc-graph:options-session-v1';
const optionSnapshotKey = 'btc-graph:option-quotes-v1';
const plotSetsKey = 'btc-graph:plot-sets-v1';
type PlotSet = { id: string; name: string; optionPoints: OptionPoint[]; selectedStrikes: Record<string, string[]>; compactDates: string[]; polylineIds?: string[] };
type PlotSetState = { activeId: string | null; sets: PlotSet[]; initialized: boolean };
const nextPlotSetName = (sets: PlotSet[]) => {
  let index = 1;
  while (sets.some(item => item.name === `Conjunto ${index}`)) index += 1;
  return `Conjunto ${index}`;
};
const readPlotSetState = (): PlotSetState => {
  try {
    const value = JSON.parse(window.localStorage.getItem(plotSetsKey) ?? 'null');
    if (!value || value.version !== 1 || !Array.isArray(value.sets)) return { activeId: null, sets: [], initialized: false };
    const ids = new Set<string>();
    const sets: PlotSet[] = value.sets.flatMap((item: unknown): PlotSet[] => {
      if (!item || typeof item !== 'object' || Array.isArray(item)) return [];
      const row = item as Record<string, unknown>;
      if (typeof row.id !== 'string' || !row.id || ids.has(row.id) || typeof row.name !== 'string' || !Array.isArray(row.optionPoints)
        || !row.selectedStrikes || typeof row.selectedStrikes !== 'object' || Array.isArray(row.selectedStrikes) || !Array.isArray(row.compactDates)
        || !Object.values(row.selectedStrikes).every(names => Array.isArray(names) && names.every(name => typeof name === 'string'))
        || !row.compactDates.every(date => typeof date === 'string')) return [];
      ids.add(row.id);
      return [{ id: row.id, name: row.name.trim().slice(0, 60) || 'Conjunto sem nome', optionPoints: restoreOptionPoints(row.optionPoints),
        selectedStrikes: row.selectedStrikes as Record<string, string[]>, compactDates: row.compactDates as string[],
        ...(Array.isArray(row.polylineIds) && row.polylineIds.every(id => typeof id === 'string') ? { polylineIds: row.polylineIds as string[] } : {}) }];
    });
    const activeId = typeof value.activeId === 'string' && sets.some(item => item.id === value.activeId) ? value.activeId : sets[0]?.id ?? null;
    return { activeId, sets, initialized: value.initialized === true || sets.length > 0 };
  } catch { return { activeId: null, sets: [], initialized: false }; }
};
const readOptionSnapshot = (): OptionSnapshot | null => {
  try {
    const value = JSON.parse(window.sessionStorage.getItem(optionSnapshotKey) ?? 'null');
    if (!value || !Array.isArray(value.instruments) || !value.summaries || typeof value.summaries !== 'object' || (value.btcUsdIndex !== null && (typeof value.btcUsdIndex !== 'number' || !Number.isFinite(value.btcUsdIndex) || value.btcUsdIndex <= 0))) return null;
    return value as OptionSnapshot;
  } catch { return null; }
};
const readOptionSession = (): OptionSession | null => {
  try {
    const value = JSON.parse(window.sessionStorage.getItem(optionSessionKey) ?? 'null');
    if (!value || typeof value.selectedStrikes !== 'object' || !value.selectedStrikes || !Array.isArray(value.compactDates) || !Array.isArray(value.optionPoints) || typeof value.markingOptions !== 'boolean' || (value.openExpiry !== null && typeof value.openExpiry !== 'string')) return null;
    return { ...value, optionPoints: restoreOptionPoints(value.optionPoints) } as OptionSession;
  } catch { return null; }
};
const positionStrikeMenu = (menu: HTMLElement, summary: HTMLElement) => {
  const width = Math.min(440, window.innerWidth - 12);
  menu.style.left = `${Math.max(6, Math.min(summary.getBoundingClientRect().left, window.innerWidth - width - 6))}px`;
};

function BitcoinQuote() {
  const [quote, setQuote] = useState<{ price: number; change: number | null } | null>(null);
  useEffect(() => {
    let active = true, attempts = 0;
    let socket: WebSocket | undefined;
    let retryTimer: number | undefined;
    let watchdog: number | undefined;
    const connect = () => {
      let lastMessage = Date.now();
      socket = new WebSocket('wss://www.deribit.com/ws/api/v2');
      socket.onopen = () => {
        lastMessage = Date.now();
        socket?.send(JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'public/set_heartbeat', params: { interval: 30 } }));
        socket?.send(JSON.stringify({ jsonrpc: '2.0', id: 2, method: 'public/subscribe', params: { channels: ['ticker.BTC-PERPETUAL.100ms'] } }));
      };
      socket.onmessage = event => {
        try {
          const message = JSON.parse(String(event.data));
          if (message.error) { socket?.close(); return; }
          if (message.method === 'heartbeat' && message.params?.type === 'test_request') {
            socket?.send(JSON.stringify({ jsonrpc: '2.0', id: 3, method: 'public/test', params: {} }));
            return;
          }
          if (message.method !== 'subscription' || message.params?.channel !== 'ticker.BTC-PERPETUAL.100ms') return;
          const data = message.params.data;
          if (typeof data?.last_price !== 'number' || !Number.isFinite(data.last_price) || data.last_price <= 0) return;
          const change = data.stats?.price_change;
          lastMessage = Date.now();
          attempts = 0;
          setQuote({ price: data.last_price, change: typeof change === 'number' && Number.isFinite(change) ? change : null });
        } catch { socket?.close(); }
      };
      socket.onerror = () => socket?.close();
      socket.onclose = () => {
        window.clearInterval(watchdog);
        if (!active) return;
        setQuote(null);
        retryTimer = window.setTimeout(connect, Math.min(30000, 2000 * 2 ** Math.min(attempts++, 4)));
      };
      watchdog = window.setInterval(() => { if (Date.now() - lastMessage > 60000) socket?.close(); }, 5000);
    };
    connect();
    return () => { active = false; window.clearTimeout(retryTimer); window.clearInterval(watchdog); socket?.close(); };
  }, []);
  const change = quote?.change;
  const direction = change == null || change === 0 ? 'neutral' : change > 0 ? 'up' : 'down';
  return <span className="bitcoin-quote" title="BTC-PERPETUAL · Deribit · variação nas últimas 24 horas" aria-label={quote ? `BTC perpetual, ${new Intl.NumberFormat('pt-BR', { maximumFractionDigits: 2 }).format(quote.price)} dólares, variação em 24 horas ${change == null ? 'indisponível' : `${change.toFixed(2)} por cento`}` : 'Cotação BTC perpetual indisponível'}>
    <strong className="bitcoin-symbol">BTC</strong><span className="bitcoin-quote-separator" aria-hidden="true">|</span>
    <span className={`bitcoin-change ${direction}`}><span aria-hidden="true">{direction === 'up' ? '▲' : direction === 'down' ? '▼' : '–'}</span> {change == null ? '—' : `${new Intl.NumberFormat('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2, signDisplay: 'exceptZero' }).format(change)}%`}</span>
    <span className="bitcoin-quote-separator" aria-hidden="true">|</span>
    <span className="bitcoin-price">{quote ? new Intl.NumberFormat('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(quote.price) : '—'}</span>
  </span>;
}

export default function App() {
  const [backtestOpen, setBacktestOpen] = useState(false);
  const [chatOpen, setChatOpen] = useState(false);
  const [monitorOpen, setMonitorOpen] = useState(false);
  const [periodMenuOpen, setPeriodMenuOpen] = useState(false);
  const [periodMenuPosition, setPeriodMenuPosition] = useState({ top: 6, left: 38 });
  const periodSelectorRef = useRef<HTMLDivElement>(null);
  const [monitorItem, setMonitorItem] = useState('');
  const [monitorItems, setMonitorItems] = useState<{ id: string; name: string }[]>([]);
  const monitorDialog = useRef<HTMLDialogElement>(null);
  const [chatResizing, setChatResizing] = useState(false);
  const [chatWidth, setChatWidth] = useState(() => {
    const min = Math.min(260, Math.max(180, window.innerWidth * 0.45));
    return Math.max(min, Math.min(380, window.innerWidth * 0.28));
  });
  const chatResizeStart = useRef<{ pointerId: number; x: number; width: number } | null>(null);
  const [initialOptions] = useState(readOptionSession);
  const [initialSnapshot] = useState(readOptionSnapshot);
  const [plotSetState, setPlotSetState] = useState<PlotSetState>(readPlotSetState);
  const [plotSetError, setPlotSetError] = useState('');
  const [editingPlotSetId, setEditingPlotSetId] = useState<string | null>(null);
  const [plotSetNameDraft, setPlotSetNameDraft] = useState('');
  const [plotSetsOpen, setPlotSetsOpen] = useState(false);
  const [plotSetsMenuLeft, setPlotSetsMenuLeft] = useState(6);
  const [selectedStrikes, setSelectedStrikes] = useState<Record<string, string[]>>(initialOptions?.selectedStrikes ?? {});
  const [compactDates, setCompactDates] = useState<string[]>(initialOptions?.compactDates ?? []);
  const [markingOptions, setMarkingOptions] = useState(initialOptions?.markingOptions ?? false);
  const [optionPoints, setOptionPoints] = useState<OptionPoint[]>(initialOptions?.optionPoints ?? []);
  const projectionRequests = useRef(new Map<string, { controller: AbortController; time: number; price: number }>());
  const [optionInstruments, setOptionInstruments] = useState<OptionInstrument[]>(initialSnapshot?.instruments ?? []);
  const [optionSummariesByName, setOptionSummariesByName] = useState<Record<string, OptionSummary>>(initialSnapshot?.summaries ?? {});
  const [btcUsdIndex, setBtcUsdIndex] = useState<number | null>(initialSnapshot?.btcUsdIndex ?? null);
  const [freshOptionNames, setFreshOptionNames] = useState<Set<string>>(() => new Set());
  const optionSnapshot = useRef<OptionSnapshot>({ instruments: optionInstruments, summaries: optionSummariesByName, btcUsdIndex });
  const [optionCatalogError, setOptionCatalogError] = useState('');
  const [optionSummaryError, setOptionSummaryError] = useState('');
  const [catalogRetry, setCatalogRetry] = useState(0);
  const [openExpiry, setOpenExpiry] = useState<string | null>(initialOptions?.openExpiry ?? null);
  useEffect(() => {
    if (!periodMenuOpen) return;
    const closeOnEscape = (event: KeyboardEvent) => { if (event.key === 'Escape') setPeriodMenuOpen(false); };
    const closeOutside = (event: PointerEvent) => {
      if (event.target instanceof window.Element && !periodSelectorRef.current?.contains(event.target)) setPeriodMenuOpen(false);
    };
    window.addEventListener('keydown', closeOnEscape);
    window.addEventListener('pointerdown', closeOutside);
    return () => {
      window.removeEventListener('keydown', closeOnEscape);
      window.removeEventListener('pointerdown', closeOutside);
    };
  }, [periodMenuOpen]);
  useEffect(() => {
    if (!openExpiry) return;
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpenExpiry(null);
    };
    window.addEventListener('keydown', closeOnEscape);
    return () => window.removeEventListener('keydown', closeOnEscape);
  }, [openExpiry]);
  const { layout, ready: layoutLoaded, update: updateLayout, updateDrawings, navigateDrawings, message: layoutMessage, retryLoad } = useLayout();
  const layoutReady = Boolean(layout);
  const timeZone = layout?.time_zone ?? 'UTC';
  const [optionsHydrated, setOptionsHydrated] = useState(false);
  useEffect(() => {
    if (!layoutLoaded || !layout || optionsHydrated) return;
    const activeSet = plotSetState.sets.find(item => item.id === plotSetState.activeId);
    if (activeSet) {
      const saved = layout.options ?? initialOptions;
      setSelectedStrikes(activeSet.selectedStrikes);
      setCompactDates(activeSet.compactDates);
      setMarkingOptions(initialOptions?.markingOptions ?? saved?.markingOptions ?? false);
      setOptionPoints(activeSet.optionPoints);
      setOpenExpiry(initialOptions?.openExpiry ?? saved?.openExpiry ?? null);
    } else if (plotSetState.initialized) {
      setSelectedStrikes({});
      setCompactDates([]);
      setMarkingOptions(false);
      setOptionPoints([]);
      setOpenExpiry(null);
    } else {
      const saved = layout.options ?? initialOptions;
      if (saved) {
        const restoredPoints = restoreOptionPoints(saved.optionPoints);
        setSelectedStrikes(saved.selectedStrikes);
        setCompactDates(saved.compactDates);
        setMarkingOptions(saved.markingOptions);
        setOptionPoints(restoredPoints);
        setOpenExpiry(saved.openExpiry);
        if (restoredPoints.length) {
          const id = crypto.randomUUID();
          setPlotSetState({ activeId: id, sets: [{ id, name: 'Conjunto 1', optionPoints: restoredPoints, selectedStrikes: saved.selectedStrikes, compactDates: saved.compactDates }], initialized: true });
        }
      }
    }
    setPlotSetState(current => {
      const legacy = current.sets.some(item => !item.polylineIds);
      const sets = current.sets.map(item => ({ ...item, polylineIds: [...new Set([...(item.polylineIds ?? []), ...item.optionPoints.flatMap(point => point.polylineId ? [point.polylineId] : [])])] }));
      const known = new Set(sets.flatMap(item => item.polylineIds));
      const unassigned = layout.drawings.filter(item => item.tool === 'polyline_price' && !known.has(item.id)).map(item => item.id);
      if (!sets.length) {
        const saved = current.initialized ? null : layout.options ?? initialOptions;
        const id = crypto.randomUUID();
        return { activeId: id, initialized: true, sets: [{ id, name: 'Conjunto 1', optionPoints: restoreOptionPoints(saved?.optionPoints), selectedStrikes: saved?.selectedStrikes ?? {}, compactDates: saved?.compactDates ?? [], polylineIds: unassigned }] };
      }
      if (legacy && unassigned.length) sets[0] = { ...sets[0], polylineIds: [...sets[0].polylineIds, ...unassigned] };
      return { ...current, sets };
    });
    setOptionsHydrated(true);
  }, [layoutLoaded, layout, optionsHydrated, initialOptions, plotSetState]);
  useEffect(() => {
    if (!optionsHydrated) return;
    const options = { selectedStrikes, compactDates, markingOptions, optionPoints, openExpiry };
    updateLayout(current => JSON.stringify(current.options ?? null) === JSON.stringify(options) ? {} : { options });
  }, [optionsHydrated, selectedStrikes, compactDates, markingOptions, optionPoints, openExpiry, updateLayout]);
  useEffect(() => {
    if (!optionsHydrated) return;
    setPlotSetState(current => {
      let activeId = current.activeId;
      let sets = current.sets;
      if (!sets.some(item => item.id === activeId) && optionPoints.length) {
        activeId = crypto.randomUUID();
        const name = `Conjunto ${sets.length + 1}`;
        sets = [...sets, { id: activeId, name, optionPoints, selectedStrikes, compactDates }];
      } else if (activeId) {
        sets = sets.map(item => item.id === activeId && (item.optionPoints !== optionPoints || item.selectedStrikes !== selectedStrikes || item.compactDates !== compactDates)
          ? { ...item, optionPoints, selectedStrikes, compactDates } : item);
      }
      const initialized = current.initialized || Boolean(activeId || sets.length);
      return activeId === current.activeId && sets === current.sets && initialized === current.initialized ? current : { activeId, sets, initialized };
    });
  }, [optionsHydrated, optionPoints, selectedStrikes, compactDates]);
  useEffect(() => {
    if (!optionsHydrated) return;
    try {
      window.localStorage.setItem(plotSetsKey, JSON.stringify({ version: 1, ...plotSetState }));
      setPlotSetError('');
    } catch { setPlotSetError('Não foi possível salvar os conjuntos neste navegador.'); }
  }, [optionsHydrated, plotSetState]);
  useLayoutEffect(() => {
    try { window.sessionStorage.setItem(optionSessionKey, JSON.stringify({ selectedStrikes, compactDates, markingOptions, optionPoints, openExpiry })); } catch { /* Storage may be unavailable. */ }
  }, [selectedStrikes, compactDates, markingOptions, optionPoints, openExpiry]);
  useLayoutEffect(() => { optionSnapshot.current = { instruments: optionInstruments, summaries: optionSummariesByName, btcUsdIndex }; }, [optionInstruments, optionSummariesByName, btcUsdIndex]);
  useEffect(() => {
    let saved: OptionSnapshot | undefined;
    const save = () => {
      if (saved === optionSnapshot.current) return;
      try { window.sessionStorage.setItem(optionSnapshotKey, JSON.stringify(optionSnapshot.current)); saved = optionSnapshot.current; } catch { /* Storage may be unavailable. */ }
    };
    const timer = window.setInterval(save, 1000);
    window.addEventListener('pagehide', save);
    return () => { window.clearInterval(timer); window.removeEventListener('pagehide', save); save(); };
  }, []);
  const [optionRefreshTick, setOptionRefreshTick] = useState(0);
  const lastOptionRefreshTick = useRef(0);
  const toggleStrike = (date: string, strike: string) => setSelectedStrikes(current => {
    const choices = current[date] ?? [];
    return { ...current, [date]: choices.includes(strike) ? choices.filter(item => item !== strike) : [...choices, strike] };
  });
  useEffect(() => {
    const controller = new AbortController();
    optionCatalog(controller.signal).then(setOptionInstruments).catch(error => { if (!controller.signal.aborted) setOptionCatalogError(error instanceof Error ? error.message : String(error)); });
    return () => controller.abort();
  }, [catalogRetry]);
  useEffect(() => {
    if (!openExpiry) return;
    let active = true; let socket: WebSocket | undefined; let timer: number | undefined; let attempts = 0;
    setFreshOptionNames(new Set()); setOptionSummaryError('Conectando às cotações da Deribit…');
    const connect = () => {
      socket = new WebSocket(`${window.location.protocol === 'https:' ? 'wss' : 'ws'}://${window.location.host}/api/opcoes/cadeia-ao-vivo?vencimento=${encodeURIComponent(openExpiry)}`);
      socket.onmessage = event => {
        if (!active) return;
        try {
          const message = JSON.parse(String(event.data));
          if (message.tipo === 'conectado') { attempts = 0; setOptionSummaryError(''); }
          if (message.tipo === 'indice' && Number.isFinite(message.preco) && message.preco > 0) setBtcUsdIndex(message.preco);
          if (message.tipo === 'cotacao' && typeof message.instrument_name === 'string') {
            setFreshOptionNames(current => current.has(message.instrument_name) ? current : new Set(current).add(message.instrument_name));
            setOptionSummariesByName(current => {
              const bid = message.bid_price ?? null, ask = message.ask_price ?? null;
              const previous = current[message.instrument_name];
              if (previous && previous.bid_price === bid && previous.ask_price === ask) return current;
              return { ...current, [message.instrument_name]: {
                instrument_name: message.instrument_name, bid_price: bid,
                ask_price: ask, creation_timestamp: Date.now(),
              } };
            });
          }
        } catch { socket?.close(); }
      };
      socket.onerror = () => socket?.close();
      socket.onclose = () => {
        if (!active) return;
        setFreshOptionNames(new Set());
        setOptionSummaryError('Conexão interrompida; reconectando às cotações…');
        timer = window.setTimeout(connect, Math.min(30000, 1000 * 2 ** Math.min(attempts++, 5)));
      };
    };
    connect();
    return () => { active = false; window.clearTimeout(timer); socket?.close(); };
  }, [openExpiry]);
  useEffect(() => {
    const now = Date.now() / 1000;
    const hasOpenPoint = optionPoints.some(point => point.kind === 'historical' && ((optionCandleEnd(point.time, point.resolution) ?? 0) > now || point.contracts.some(contract => contract.state === 'error')));
    if (!hasOpenPoint) return;
    const timer = window.setInterval(() => setOptionRefreshTick(value => value + 1), 15000);
    return () => window.clearInterval(timer);
  }, [optionPoints]);
  useEffect(() => {
    if (!layoutReady) return;
    let active = true;
    const refreshOpenPoints = optionRefreshTick > lastOptionRefreshTick.current;
    if (refreshOpenPoints) lastOptionRefreshTick.current = optionRefreshTick;
    const now = Date.now() / 1000;
    for (const point of optionPoints) {
      if (point.kind !== 'historical') continue;
      for (const contract of point.contracts) {
        const candleIsOpen = (optionCandleEnd(point.time, point.resolution) ?? 0) > now;
        if (contract.state !== 'loading' && contract.candle_version === 1 && !((candleIsOpen || contract.state === 'error') && refreshOpenPoints)) continue;
        void optionCandle(contract.instrument_name, point.time, point.resolution).then(result => {
          if (!active) return;
          setOptionPoints(current => current.map(item => item.kind !== 'historical' || item.id !== point.id || item.time !== point.time || item.resolution !== point.resolution ? item : { ...item, contracts: item.contracts.map(row => row.instrument_name === contract.instrument_name ? { ...row, state: result.status, high: result.high, low: result.low, candle_version: 1 } : row) }));
        }).catch(() => {
          if (!active) return;
          setOptionPoints(current => current.map(item => item.kind !== 'historical' || item.id !== point.id || item.time !== point.time || item.resolution !== point.resolution ? item : { ...item, contracts: item.contracts.map(row => row.instrument_name === contract.instrument_name ? { ...row, state: 'error', high: null, low: null, candle_version: 1 } : row) }));
        });
      }
    }
    return () => { active = false; };
  }, [optionPoints, optionRefreshTick, layoutReady]);
  useEffect(() => {
    const requests = projectionRequests.current;
    for (const [id, request] of requests) {
      const point = optionPoints.find(item => item.id === id && item.kind === 'projection');
      if (!point || point.time !== request.time || point.price !== request.price) { request.controller.abort(); requests.delete(id); }
    }
    if (!layoutReady) return;
    for (const point of optionPoints) {
      if (point.kind !== 'projection' || !point.contracts.some(row => row.state === 'loading') || requests.has(point.id)) continue;
      const controller = new AbortController();
      requests.set(point.id, { controller, time: point.time, price: point.price });
      void optionProjection(point.contracts.map(row => row.instrument_name), point.time, point.price, controller.signal).then(result => {
        if (controller.signal.aborted) return;
        setOptionPoints(current => current.map(item => item.kind !== 'projection' || item.id !== point.id
          || item.time !== point.time || item.price !== point.price ? item : { ...item,
          contracts: item.contracts.map(row => ({ ...row, ...result.contracts.find(value => value.instrument_name === row.instrument_name)! })) }));
      }).catch(error => {
        if (controller.signal.aborted) return;
        setOptionPoints(current => current.map(item => item.kind !== 'projection' || item.id !== point.id ? item : { ...item,
          contracts: item.contracts.map(row => ({ ...row, state: 'error', estimate_btc: null, reference: null,
            reason: error instanceof Error ? error.message : 'Projeção indisponível' })) }));
      }).finally(() => { if (requests.get(point.id)?.controller === controller) requests.delete(point.id); });
    }
  }, [optionPoints, layoutReady]);
  useEffect(() => {
    const requests = projectionRequests.current;
    return () => { for (const request of requests.values()) request.controller.abort(); requests.clear(); };
  }, []);
  useEffect(() => {
    const cancel = (event: KeyboardEvent) => { if (event.key === 'Escape') setMarkingOptions(false); };
    window.addEventListener('keydown', cancel);
    return () => window.removeEventListener('keydown', cancel);
  }, []);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [selectedDrawingIds, setSelectedDrawingIds] = useState<string[]>([]);
  const clearSelection = useCallback(() => { setSelectedId(null); setSelectedDrawingIds([]); }, []);
  const selectItem = (id: string | null, additive = false) => {
    if (id && additive && !optionPoints.some(point => point.id === id)) {
      setSelectedId(null);
      setSelectedDrawingIds(current => current.includes(id) ? current.filter(item => item !== id) : [...current, id]);
      return;
    }
    if (id && optionPoints.some(point => point.id === id)) {
      setSelectedId(id);
      setSelectedDrawingIds([]);
      return;
    }
    setSelectedId(null);
    setSelectedDrawingIds(id ? [id] : []);
  };
  const [lineMenuOpen, setLineMenuOpen] = useState(false);
  const [colorMenuOpen, setColorMenuOpen] = useState(false);
  const [drawingTool, setDrawingTool] = useState<DrawingTool | null>(null);
  const [toolbarOffset, setToolbarOffset] = useState({ x: 0, y: 0 });
  const [historyAction, setHistoryAction] = useState(0);
  const opacityGroup = useRef<string | undefined>(undefined);
  const toolbarDrag = useRef<{ pointerId: number; x: number; y: number; offsetX: number; offsetY: number } | null>(null);
  useEffect(() => { setLineMenuOpen(false); setColorMenuOpen(false); }, [selectedId, selectedDrawingIds.join('|')]);
  const deleteSelected = useCallback(() => {
    if (selectedId && optionPoints.some(point => point.id === selectedId)) setOptionPoints(points => points.filter(item => item.id !== selectedId));
    else if (selectedDrawingIds.length) {
      const selected = new Set(selectedDrawingIds);
      updateDrawings(drawings => drawings.filter(item => !selected.has(item.id)));
    } else return;
    setSelectedId(null);
    setSelectedDrawingIds([]);
  }, [selectedId, selectedDrawingIds, optionPoints, updateDrawings]);
  const addPolylineToPlotSet = (id: string) => setPlotSetState(current => ({ ...current, sets: current.sets.map(item => item.id === current.activeId
    ? { ...item, polylineIds: [...new Set([...(item.polylineIds ?? []), id])] } : item) }));
  useEffect(() => {
    const blocked = (event: ClipboardEvent) => event.defaultPrevented || clipboardEditable(event.target) || backtestOpen
      || document.body.classList.contains('target-mode-enabled') || Boolean(document.querySelector('dialog[open]'));
    const copy = (event: ClipboardEvent) => {
      if (blocked(event) || !event.clipboardData || !layout || !selectedDrawingIds.length || window.getSelection()?.toString()) return;
      const selected = layout.drawings.filter(item => selectedDrawingIds.includes(item.id));
      if (!selected.length) return;
      event.clipboardData.setData('text/plain', JSON.stringify({ kind: drawingClipboardKind, drawings: selected }));
      event.preventDefault();
    };
    const paste = (event: ClipboardEvent) => {
      if (blocked(event) || !event.clipboardData || !layout) return;
      const text = event.clipboardData.getData('text/plain');
      if (!text || text.length > 2_000_000) return;
      try {
        const value = JSON.parse(text);
        if (value?.kind !== drawingClipboardKind || !Array.isArray(value.drawings) || !value.drawings.length || value.drawings.length + layout.drawings.length > 10000) return;
        const drawings = value.drawings.map(clipboardDrawing);
        if (drawings.some((item: Drawing | null) => !item)) return;
        const pasted = drawings as Drawing[];
        event.preventDefault();
        updateDrawings(current => [...current, ...pasted]);
        pasted.filter(item => item.tool === 'polyline_price').forEach(item => addPolylineToPlotSet(item.id));
        setSelectedId(null);
        setSelectedDrawingIds(pasted.map(item => item.id));
        setDrawingTool(null);
        setHistoryAction(current => current + 1);
      } catch { /* Ignore clipboard content that is not a valid drawing. */ }
    };
    window.addEventListener('copy', copy);
    window.addEventListener('paste', paste);
    return () => { window.removeEventListener('copy', copy); window.removeEventListener('paste', paste); };
  }, [layout, selectedDrawingIds, backtestOpen, updateDrawings]);
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (!event.ctrlKey || event.altKey || event.metaKey || event.shiftKey || event.isComposing || event.defaultPrevented || document.body.classList.contains('target-mode-enabled') || document.querySelector('dialog[open]')) return;
      const key = event.key.toLowerCase();
      if (key !== 'z' && key !== 'y') return;
      const target = event.target;
      if (target instanceof window.Element && (target.closest('input:not([type="range"]):not([type="checkbox"]):not([type="radio"]), textarea, [contenteditable]:not([contenteditable="false"])') || (target instanceof window.HTMLElement && target.isContentEditable))) return;
      if (!navigateDrawings(key === 'z' ? 'undo' : 'redo')) return;
      event.preventDefault();
      opacityGroup.current = undefined;
      setDrawingTool(null);
      clearSelection();
      setHistoryAction(value => value + 1);
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [navigateDrawings]);
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Delete' || (!selectedId && !selectedDrawingIds.length) || event.repeat || event.isComposing || event.defaultPrevented || event.ctrlKey || event.altKey || event.metaKey || event.shiftKey || document.body.classList.contains('target-mode-enabled') || document.querySelector('dialog[open]')) return;
      const target = event.target;
      if (target instanceof window.Element && (target.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"])') || (target instanceof window.HTMLElement && target.isContentEditable))) return;
      event.preventDefault();
      deleteSelected();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [selectedId, selectedDrawingIds, deleteSelected]);
  const resolution = layout?.resolution ?? '1D';
  const expiryDates = [...new Set(optionInstruments.map(item => item.expiration_timestamp))].sort((a, b) => a - b);
  const timezoneDialog = useRef<HTMLDialogElement>(null);
  const chatWidthMin = Math.min(260, Math.max(180, window.innerWidth * 0.45));
  const chatWidthMax = Math.min(720, Math.max(chatWidthMin, window.innerWidth - 320));
  const resizeChatWidth = (width: number) => {
    setChatWidth(Math.min(chatWidthMax, Math.max(chatWidthMin, width)));
  };
  const [page, setPage] = useState<Page | null>(null);
  const [data, setData] = useState<ChartCandle[]>([]);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [retry, setRetry] = useState(0);
  const [connection, setConnection] = useState<'waiting' | 'live' | 'offline'>('waiting');
  const [lastUpdate, setLastUpdate] = useState<number | null>(null);
  const dataRef = useRef<ChartCandle[]>([]);
  const pageRef = useRef<Page | null>(null);
  const controllerRef = useRef<AbortController | null>(null);
  const pendingRef = useRef(false);
  const generation = useRef(0);
  const snapshotGeneration = useRef(0);

  useEffect(() => {
    if (!layout) return;
    const controller = new AbortController();
    controllerRef.current = controller;
    const current = ++generation.current;
    let unsubscribe: (() => void) | null = null;
    let retryTimer: number | undefined;
    let attempts = 0;
    let volumePending = false;
    let volumeRequestedAt = 0;
    pendingRef.current = false;
    pageRef.current = null;
    setPage(null);
    dataRef.current = [];
    setData([]);
    setError('');
    setLoading(true);
    setConnection('waiting');
    setLastUpdate(null);
    const schedule = () => {
      if (controller.signal.aborted) return;
      attempts += 1;
      retryTimer = window.setTimeout(() => { void connect(); }, Math.min(30000, 2000 * 2 ** Math.min(attempts - 1, 4)));
    };
    const refreshVolume = async () => {
      if (volumePending || Date.now() - volumeRequestedAt < 5000) return;
      volumePending = true;
      volumeRequestedAt = Date.now();
      const snapshot = snapshotGeneration.current;
      try {
        // Include the preceding candle to finalize its volume after a rollover.
        const recent = await candles(resolution, controller.signal, undefined, undefined, 2);
        if (controller.signal.aborted || generation.current !== current || snapshotGeneration.current !== snapshot) return;
        const volumes = new Map(recent.candles.filter(candle => Number.isFinite(candle.volume) && candle.volume! >= 0).map(candle => [candle.time, candle.volume!]));
        let changed = false;
        const next = dataRef.current.map(candle => {
          const volume = volumes.get(candle.time);
          if (volume === undefined || volume === candle.volume) return candle;
          changed = true;
          return { ...candle, volume };
        });
        if (changed) { dataRef.current = next; setData(next); }
      } catch {
        // Keep the last known totals and the price stream; retry on a later tick.
      } finally { volumePending = false; }
    };
    const connect = async () => {
      try {
        setConnection('waiting');
        ++snapshotGeneration.current;
        pendingRef.current = false;
        const result = await candles(resolution, controller.signal);
        if (generation.current !== current || controller.signal.aborted) return;
        if (!result.candles.length) throw new Error('Histórico atual vazio.');
        pageRef.current = result;
        setPage(result);
        dataRef.current = result.candles;
        setData(result.candles);
        setError('');
        setLoading(false);
        if (!result.as_of || !Number.isFinite(result.as_of)) throw new Error('Horário da referência indisponível.');
        let lastMinute = Math.floor(result.as_of / 60) * 60000;
        unsubscribe = subscribeCandles({
          onCandle: (minute) => {
            const last = dataRef.current[dataRef.current.length - 1];
            if (!last || (lastMinute && (minute.tick < lastMinute || minute.tick > lastMinute + 60000))) return false;
            const updated = mergeMinute(last, minute, resolution);
            if (!updated) return false;
            lastMinute = minute.tick;
            const next = updated.time === last.time ? [...dataRef.current.slice(0, -1), updated] : [...dataRef.current, updated];
            dataRef.current = next;
            setData(next);
            setLastUpdate(Date.now());
            attempts = 0;
            if (minute.volume !== undefined) void refreshVolume();
            return true;
          },
          onStatus: setConnection,
          onReconnect: () => { unsubscribe = null; schedule(); },
        });
      } catch (err: unknown) {
        if (controller.signal.aborted || generation.current !== current) return;
        setConnection('offline');
        if (!dataRef.current.length) {
          try {
            const local = await localCandles(resolution, controller.signal);
            if (controller.signal.aborted || generation.current !== current) return;
            pageRef.current = local;
            setPage(local);
            dataRef.current = local.candles;
            setData(local.candles);
          } catch {
            if (!controller.signal.aborted) setError(err instanceof Error ? err.message : 'Dados indisponíveis.');
          }
        }
        setLoading(false);
        schedule();
      }
    };
    void connect();
    return () => { controller.abort(); ++generation.current; window.clearTimeout(retryTimer); unsubscribe?.(); };
  }, [resolution, retry, !!layout]);

  const older = useCallback(() => {
    const currentPage = pageRef.current;
    const controller = controllerRef.current;
    if (!currentPage || currentPage.next_before === null || !controller || pendingRef.current || error) return;
    const current = generation.current;
    const snapshot = snapshotGeneration.current;
    pendingRef.current = true;
    candles(resolution, controller.signal, currentPage.next_before, currentPage.version).then((result) => {
      if (generation.current !== current || snapshotGeneration.current !== snapshot) return;
      pageRef.current = result;
      setPage(result);
      const next = [...result.candles, ...dataRef.current];
      dataRef.current = next;
      setData(next);
    }).catch((err: unknown) => {
      if (!controller.signal.aborted && generation.current === current && snapshotGeneration.current === snapshot) {
        if (err instanceof DataChanged) {
          pageRef.current = null;
          setPage(null);
          setData([]);
        }
        setError(err instanceof Error ? err.message : 'Erro ao carregar histórico.');
      }
    }).finally(() => { if (generation.current === current && snapshotGeneration.current === snapshot) pendingRef.current = false; });
  }, [resolution, error]);

  if (!layout) return <main><div className="layout-loading" role="status">{layoutMessage}{layoutMessage !== 'Carregando layout…' && <button type="button" onClick={retryLoad}>Tentar novamente</button>}</div></main>;

  const activatePlotSet = (id: string) => {
    const selected = plotSetState.sets.find(item => item.id === id);
    if (!selected) return;
    setPlotSetState(current => ({ ...current, activeId: id }));
    setOptionPoints(restoreOptionPoints(selected.optionPoints));
    setSelectedStrikes(selected.selectedStrikes);
    setCompactDates(selected.compactDates);
    setMarkingOptions(false);
    setOpenExpiry(null);
    setDrawingTool(null);
    clearSelection();
  };
  const createPlotSet = () => {
    const id = crypto.randomUUID();
    const item: PlotSet = { id, name: nextPlotSetName(plotSetState.sets), optionPoints: [], selectedStrikes: {}, compactDates: [], polylineIds: [] };
    setPlotSetState(current => ({ activeId: id, sets: [...current.sets, item], initialized: true }));
    setOptionPoints([]);
    setSelectedStrikes({});
    setCompactDates([]);
    setMarkingOptions(false);
    setOpenExpiry(null);
    setDrawingTool(null);
    clearSelection();
  };
  const renamePlotSet = (id: string, value: string) => {
    const name = value.trim().slice(0, 60);
    if (!name) return;
    setPlotSetState(current => ({ ...current, sets: current.sets.map(item => item.id === id ? { ...item, name } : item) }));
  };
  const deletePlotSet = (id: string) => {
    const remaining = plotSetState.sets.filter(item => item.id !== id);
    if (plotSetState.activeId === id) {
      const replacement = remaining[0];
      setPlotSetState({ activeId: replacement?.id ?? null, sets: remaining, initialized: true });
      setOptionPoints(replacement?.optionPoints ?? []);
      setSelectedStrikes(replacement?.selectedStrikes ?? {});
      setCompactDates(replacement?.compactDates ?? []);
      setMarkingOptions(false);
      setOpenExpiry(null);
      setDrawingTool(null);
      clearSelection();
    } else setPlotSetState(current => ({ ...current, sets: current.sets.filter(item => item.id !== id) }));
  };
  const addOptionPoints = (points: OptionPointDraft[]) => {
    const names = [...new Set(compactDates.flatMap(date => selectedStrikes[date] ?? []))];
    const instruments = names.map(name => optionInstruments.find(item => item.instrument_name === name))
      .filter((item): item is OptionInstrument => Boolean(item));
    if (!instruments.length) return;
    const contracts = instruments.map(item => ({ instrument_name: item.instrument_name, option_type: item.option_type,
      strike: item.strike, quote_currency: item.settlement_currency, expiration_timestamp: item.expiration_timestamp }));
    setOptionPoints(current => [...current, ...points.map((point): OptionPoint => {
      const common = { id: crypto.randomUUID(), resolution };
      return point.kind === 'projection'
        ? { ...point, ...common, model_version: 1, contracts: contracts.map(row => ({ ...row, state: 'loading', estimate_btc: null, reason: null, reference: null })) }
        : { ...point, ...common, contracts: contracts.map(row => ({ ...row, state: 'loading', high: null, low: null })) };
    })]);
  };
  const addOptionPoint = (point: OptionPointDraft) => addOptionPoints([point]);
  const contractExpiration = (contract: OptionPoint['contracts'][number]) => contract.expiration_timestamp
    ?? optionInstruments.find(item => item.instrument_name === contract.instrument_name)?.expiration_timestamp;
  const activeOptionPoints = optionPoints.filter(point => !point.polylineId || layout.drawings.some(drawing => drawing.id === point.polylineId));
  const activePolylineIds = new Set(plotSetState.sets.find(item => item.id === plotSetState.activeId)?.polylineIds ?? []);
  const activeDrawings = optionsHydrated ? layout.drawings.filter(item => item.tool !== 'polyline_price' || activePolylineIds.has(item.id)) : layout.drawings;
  const hasPlottedExpiry = (timestamp: number) => activeOptionPoints.some(point => point.contracts.some(contract => contractExpiration(contract) === timestamp));
  const removePlottedContracts = (matches: (contract: OptionPoint['contracts'][number]) => boolean) => {
    const removedPointIds = new Set(optionPoints
      .filter(point => point.contracts.every(matches))
      .map(point => point.id));
    setOptionPoints(current => current.map((point): OptionPoint | null => {
      if (point.kind === 'historical') {
        const contracts = point.contracts.filter(contract => !matches(contract));
        return contracts.length ? { ...point, contracts } : null;
      }
      const contracts = point.contracts.filter(contract => !matches(contract));
      return contracts.length ? { ...point, contracts } : null;
    }).filter((point): point is OptionPoint => point !== null));
    setSelectedId(current => current && removedPointIds.has(current) ? null : current);
  };
  const removePlottedExpiry = (timestamp: number) => removePlottedContracts(contract => contractExpiration(contract) === timestamp);
  const moveOptionPoint = (id: string, anchor: OptionPointDraft) => setOptionPoints(current => current.map(point => {
    if (point.id !== id || point.kind !== anchor.kind) return point;
    if (point.kind === 'historical' && anchor.kind === 'historical') {
      const movedToAnotherCandle = point.time !== anchor.time;
      return { ...point, ...anchor, contracts: movedToAnotherCandle
        ? point.contracts.map(contract => ({ ...contract, state: 'loading', high: null, low: null, candle_version: undefined }))
        : point.contracts };
    }
    if (point.kind === 'projection' && anchor.kind === 'projection') {
      const changedAnchor = point.time !== anchor.time || point.price !== anchor.price;
      return { ...point, ...anchor, contracts: changedAnchor
        ? point.contracts.map(contract => ({ ...contract, state: 'loading', estimate_btc: null, reference: null, reason: null }))
        : point.contracts };
    }
    return point;
  }));
  const movePolylineCards = (id: string, anchors: (OptionPointDraft | null)[]) => setOptionPoints(current => current.map(point => {
    if (point.polylineId !== id || point.polylineIndex === undefined) return point;
    const anchor = anchors[point.polylineIndex];
    if (!anchor) return point;
    const changed = point.kind !== anchor.kind || point.time !== anchor.time || point.resolution !== resolution
      || (anchor.kind === 'projection' && point.price !== anchor.price);
    const common = { id: point.id, resolution, polylineId: id, polylineIndex: point.polylineIndex, boxOffset: point.boxOffset };
    if (!changed && point.kind === 'historical' && anchor.kind === 'historical') return { ...point, ...anchor, ...common };
    if (!changed && point.kind === 'projection' && anchor.kind === 'projection') return { ...point, ...anchor, ...common };
    const contracts = point.contracts.map(row => ({ instrument_name: row.instrument_name, option_type: row.option_type, strike: row.strike, quote_currency: row.quote_currency, expiration_timestamp: row.expiration_timestamp }));
    return anchor.kind === 'historical'
      ? { ...anchor, ...common, contracts: contracts.map(row => ({ ...row, state: 'loading', high: null, low: null })) }
      : { ...anchor, ...common, model_version: 1, contracts: contracts.map(row => ({ ...row, state: 'loading', estimate_btc: null, reason: null, reference: null })) };
  }));

  return <main onPointerDown={(event) => { const target = event.target; if (target instanceof window.Element) { const openMenu = event.currentTarget.querySelector('.expiry-tab-menu[open]'); if (openMenu && !openMenu.contains(target) && !target.closest('.expiry-tab-menu')) setOpenExpiry(null); } if (event.button === 0 && (selectedId || selectedDrawingIds.length) && target instanceof window.Element && !target.closest('.drawing-settings, .drawing-hit, .drawing-rect, .drawing-handle')) clearSelection(); }}>
    <header>
      <div className="identity"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true"><circle cx="12" cy="12" r="9" stroke="#7db5ff" strokeWidth="1.5" /><path d="M12 5.5v13M5.5 12h13" stroke="#7db5ff" strokeWidth="1.2" strokeLinecap="round" /><circle cx="12" cy="12" r="2" fill="#e4ebf3" /></svg><button type="button" className="identity-home" aria-label="Início — Canvas de análise" title="Início" onClick={() => setBacktestOpen(false)}><strong>OPTIMO</strong></button></div>
      <nav className="expiry-tabs" aria-label="Datas de vencimento">
        {optionCatalogError && <button type="button" className="expiry-error" onClick={() => { setOptionCatalogError(''); setCatalogRetry(value => value + 1); }}>Opções indisponíveis · tentar novamente</button>}
        {expiryDates.map(timestamp => {
          const date = String(timestamp), label = formatExpiry(timestamp), choices = selectedStrikes[date] ?? [];
          const plotted = hasPlottedExpiry(timestamp);
          const compact = compactDates.includes(date);
          const instruments = optionInstruments.filter(item => item.expiration_timestamp === timestamp).sort((a, b) => a.strike - b.strike || a.option_type.localeCompare(b.option_type));
          const strikes = [...new Set(instruments.map(item => item.strike))];
          const bySide = new Map<string, OptionInstrument>();
          for (const item of instruments) {
            const key = `${item.option_type}:${item.strike}`;
            if (!bySide.has(key) || item.settlement_currency === 'BTC') bySide.set(key, item);
          }
          const displayContract = (name: string) => { const item = optionInstruments.find(candidate => candidate.instrument_name === name); return item ? `${item.option_type === 'call' ? 'Call' : 'Put'} ${new Intl.NumberFormat('pt-BR', { maximumFractionDigits: 8 }).format(item.strike)}` : name; };
          return <details key={date} open={openExpiry === date} className="expiry-tab expiry-tab-menu" onToggle={event => { const details = event.currentTarget; if (details.open) { details.parentElement?.querySelectorAll('details[open]').forEach(other => { if (other instanceof window.HTMLDetailsElement && other !== details) other.open = false; }); setOpenExpiry(date); } else setOpenExpiry(current => current === date ? null : current); }}>
            <summary className={plotted ? 'expiry-has-plotted' : undefined} onClick={event => { const menu = event.currentTarget.parentElement?.querySelector('.strike-menu'); if (menu instanceof window.HTMLElement) positionStrikeMenu(menu, event.currentTarget); if (compact && event.currentTarget.parentElement?.hasAttribute('open')) { event.preventDefault(); setCompactDates(current => current.filter(item => item !== date)); } }}>
              {plotted && <span className="expiry-eye-preview" aria-label="Prévia visual do olho"><svg className="expiry-eye-open" viewBox="0 0 24 24" aria-hidden="true"><path d="M2 12s3.5-6 10-6 10 6 10 6-3.5 6-10 6S2 12 2 12Z"/><circle cx="12" cy="12" r="2.5"/></svg><svg className="expiry-eye-closed" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 10c2 3 5 5 9 5s7-2 9-5M6 14l-1.5 2M12 15v2.5M18 14l1.5 2"/></svg></span>}
              {label}{plotted && <><span className="expiry-plotted-dot" aria-hidden="true" /><button type="button" className="expiry-plotted-remove" aria-label={`Remover contratos plotados de ${label}`} title={`Remover contratos plotados de ${label}`} onPointerDown={event => event.stopPropagation()} onClick={event => { event.preventDefault(); event.stopPropagation(); removePlottedExpiry(timestamp); }}>×</button></>}
            </summary>
            <div ref={element => { const summary = element?.parentElement?.querySelector(':scope > summary'); if (element && openExpiry === date && summary instanceof window.HTMLElement) positionStrikeMenu(element, summary); }} className={`strike-menu${compact ? ' strike-menu-compact' : ''}`} aria-label={`Strikes de ${label}`}>
              {compact ? <div className="strike-selection" aria-label="Strikes selecionados">
                {choices.map(name => <span key={name} className="strike-selection-item"><span aria-hidden="true">✓</span> {displayContract(name)}</span>)}
                <button type="button" className="strike-add" aria-label="Adicionar pontos ao gráfico" aria-pressed={markingOptions} title="Adicionar pontos ao gráfico" onClick={() => { setDrawingTool(null); clearSelection(); setMarkingOptions(true); }}>+</button>
                <button type="button" className="strike-clear" aria-label="Limpar seleção de strikes" title="Limpar seleção" onClick={event => { setSelectedStrikes(current => ({ ...current, [date]: [] })); setCompactDates(current => current.filter(item => item !== date)); setMarkingOptions(false); removePlottedExpiry(timestamp); const details = event.currentTarget.closest('details'); if (details) details.open = false; }}>×</button>
              </div> : <>
              {optionCatalogError && <div className="strike-error" role="alert">{optionCatalogError}</div>}
              <div className="strike-menu-table"><table>
                <thead><tr><th scope="col">C</th><th scope="col" className="quote-bid" aria-label="Bid da call em BTC">Bid</th><th scope="col" className="quote-ask" aria-label="Ask da call em BTC">Ask</th><th scope="col">Price</th><th scope="col" className="quote-bid" aria-label="Bid da put em BTC">Bid</th><th scope="col" className="quote-ask" aria-label="Ask da put em BTC">Ask</th><th scope="col">P</th></tr></thead>
                <tbody>{strikes.map((strike, index) => {
                  const call = bySide.get(`call:${strike}`), put = bySide.get(`put:${strike}`);
                  const callQuote = call ? optionSummariesByName[call.instrument_name] : undefined, putQuote = put ? optionSummariesByName[put.instrument_name] : undefined;
                  const quoteClass = (side: 'bid' | 'ask', instrument: OptionInstrument | undefined, quote: OptionSummary | undefined) => `quote-${side}${instrument && quote && !freshOptionNames.has(instrument.instrument_name) ? ' quote-cached' : ''}`;
                  const quoteTitle = (instrument: OptionInstrument | undefined, quote: OptionSummary | undefined) => instrument && quote && !freshOptionNames.has(instrument.instrument_name) ? 'Última cotação armazenada; aguardando atualização.' : undefined;
                  const price = new Intl.NumberFormat('pt-BR', { maximumFractionDigits: 8 }).format(strike);
                  const nextStrike = strikes[index + 1];
                  const showIndex = btcUsdIndex !== null && (index === 0 && btcUsdIndex < strike || nextStrike !== undefined && btcUsdIndex >= strike && btcUsdIndex < nextStrike || nextStrike === undefined && btcUsdIndex >= strike);
                  const markerTop = btcUsdIndex !== null && index === 0 && btcUsdIndex < strike ? '0%' : '100%';
                  const outside = btcUsdIndex !== null && (btcUsdIndex < strikes[0] || btcUsdIndex > strikes[strikes.length - 1]);
                  return <tr key={strike}>
                  <td>{call && <input type="checkbox" aria-label={`Call ${price}`} checked={choices.includes(call.instrument_name)} onChange={event => { if (!event.currentTarget.checked) removePlottedContracts(contract => contract.instrument_name === call.instrument_name); toggleStrike(date, call.instrument_name); }} />}</td>
                  <td className={quoteClass('bid', call, callQuote)} title={quoteTitle(call, callQuote)}>{formatOptionValue(callQuote?.bid_price, call?.settlement_currency, btcUsdIndex)}</td><td className={quoteClass('ask', call, callQuote)} title={quoteTitle(call, callQuote)}>{formatOptionValue(callQuote?.ask_price, call?.settlement_currency, btcUsdIndex)}</td>
                  <td>{price}{showIndex && <span className="strike-index-line" style={{ top: markerTop }} aria-label={`Índice BTC/USD: ${new Intl.NumberFormat('pt-BR', { maximumFractionDigits: 2 }).format(btcUsdIndex)}${outside ? ', fora da faixa de strikes' : ''}`} title={`Último índice BTC/USD disponível${outside ? ' · fora da faixa de strikes' : ''}`}><span className="strike-index-value">{outside ? (btcUsdIndex < strikes[0] ? '‹ ' : '› ') : ''}{new Intl.NumberFormat('pt-BR', { maximumFractionDigits: 2 }).format(btcUsdIndex)}</span></span>}</td>
                  <td className={quoteClass('bid', put, putQuote)} title={quoteTitle(put, putQuote)}>{formatOptionValue(putQuote?.bid_price, put?.settlement_currency, btcUsdIndex)}</td><td className={quoteClass('ask', put, putQuote)} title={quoteTitle(put, putQuote)}>{formatOptionValue(putQuote?.ask_price, put?.settlement_currency, btcUsdIndex)}</td>
                  <td>{put && <input type="checkbox" aria-label={`Put ${price}`} checked={choices.includes(put.instrument_name)} onChange={event => { if (!event.currentTarget.checked) removePlottedContracts(contract => contract.instrument_name === put.instrument_name); toggleStrike(date, put.instrument_name); }} />}</td>
                </tr>; })}</tbody>
              </table></div>
              <div className="strike-menu-actions"><button type="button" onClick={event => { if (choices.length) { setCompactDates(current => [...current.filter(item => item !== date), date]); setDrawingTool(null); clearSelection(); setMarkingOptions(true); } else { const details = event.currentTarget.closest('details'); if (details) details.open = false; } }}>OK</button></div>
              </>}
            </div>
          </details>;
        })}
        <div className={`plot-sets-menu${plotSetsOpen ? ' open' : ''}`}>
          <button type="button" className="plot-sets-trigger" aria-label="Conjuntos de dados plotados" title="Conjuntos plotados" aria-expanded={plotSetsOpen} aria-controls="plot-sets-dropdown" onClick={event => { const width = Math.min(320, window.innerWidth - 12); setPlotSetsMenuLeft(Math.max(6, Math.min(event.currentTarget.getBoundingClientRect().left, window.innerWidth - width - 6))); setPlotSetsOpen(open => !open); }}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 3h13l4 4v14H3V3h1Z"/><path d="M7 3v6h10V3M7 21v-8h10v8"/><path d="M9 16h6"/></svg></button>
          {plotSetsOpen && <div id="plot-sets-dropdown" className="plot-sets-dropdown" role="group" aria-label="Conjuntos de dados plotados" style={{ left: plotSetsMenuLeft }}>
            <div className="plot-sets-heading"><strong>Conjuntos plotados</strong><button type="button" className="plot-set-new" onClick={createPlotSet}>+ Novo conjunto</button></div>
            {plotSetError && <p className="plot-set-error" role="alert">{plotSetError}</p>}
            {plotSetState.sets.length ? <ul className="plot-set-list">{plotSetState.sets.map(item => <li key={item.id} className={plotSetState.activeId === item.id ? 'active' : undefined}>
              {editingPlotSetId === item.id ? <input className="plot-set-name-input" aria-label="Nome do conjunto" autoFocus maxLength={60} value={plotSetNameDraft} onChange={event => setPlotSetNameDraft(event.target.value)} onBlur={() => { renamePlotSet(item.id, plotSetNameDraft); setEditingPlotSetId(null); }} onKeyDown={event => { if (event.key === 'Enter') event.currentTarget.blur(); }} /> : <button type="button" className="plot-set-select" aria-current={plotSetState.activeId === item.id ? 'true' : undefined} role="menuitem" onClick={() => { activatePlotSet(item.id); setPlotSetsOpen(false); }}><strong>{item.name}</strong><small>{item.optionPoints.length} {item.optionPoints.length === 1 ? 'ponto' : 'pontos'}</small></button>}
              <div className="plot-set-actions"><button type="button" aria-label={`Renomear ${item.name}`} title="Renomear conjunto" onClick={() => { setPlotSetNameDraft(item.name); setEditingPlotSetId(item.id); }}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m4 16.5-.8 4.3 4.3-.8L20 7.5 16.5 4 4 16.5Z"/><path d="m14.5 6 3.5 3.5"/></svg></button><button type="button" className="danger" aria-label={`Excluir ${item.name}`} title="Excluir conjunto" onClick={() => deletePlotSet(item.id)}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M9 7V4h6v3m3 0-1 13H7L6 7m4 4v5m4-5v5"/></svg></button></div>
            </li>)}</ul> : <p className="plot-set-empty">Nenhum conjunto salvo. O primeiro será criado ao plotar dados.</p>}
          </div>}
        </div>
      </nav>
      <OptionsPanel />
    </header>
    <div className={`app-workspace${chatOpen ? ' chat-open' : ''}${chatResizing ? ' chat-resizing' : ''}${monitorOpen ? ' monitor-open' : ''}`}>
    <div className="app-main-content">
    {backtestOpen ? <BacktestScreen onBack={() => setBacktestOpen(false)} /> : <>
    <section className="chart-area">
      <div className="chart-quote"><BitcoinQuote /></div>
      <aside className="drawing-toolbar" aria-label="Ferramentas de desenho">
        <div className="period-selector" ref={periodSelectorRef}>
          <button type="button" className="period-selector-trigger" aria-label={`Período do gráfico: ${resolutionOptions.find(([value]) => value === resolution)?.[1] ?? resolution}`} title="Escolher período do gráfico" aria-expanded={periodMenuOpen} aria-controls="period-menu" onClick={event => { const bounds = event.currentTarget.getBoundingClientRect(); setPeriodMenuPosition({ top: bounds.top, left: bounds.right + 4 }); setPeriodMenuOpen(open => !open); }}>
            {resolutionOptions.find(([value]) => value === resolution)?.[1] ?? resolution}
          </button>
          {periodMenuOpen && <div id="period-menu" className="period-menu" role="group" aria-label="Intervalos de tempo" style={{ top: periodMenuPosition.top, left: periodMenuPosition.left }}>
            {resolutionOptions.map(([value, label]) => <button key={value} type="button" aria-pressed={resolution === value} onClick={() => { updateLayout({ resolution: value }); setPeriodMenuOpen(false); }}>{label}</button>)}
          </div>}
        </div>
        <div className="toolbar-separator" aria-hidden="true" />
        <div className="drawing-tools">
        <button type="button" aria-label="Polyline" title="Polyline: clique para adicionar pontos; botão direito, clique duplo ou Enter para finalizar; Esc cancela" aria-pressed={drawingTool === 'polyline'} onClick={() => { setMarkingOptions(false); clearSelection(); setDrawingTool((current) => current === 'polyline' ? null : 'polyline'); }}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 17 9 7 15 15 21 5"/><circle cx="3" cy="17" r="1.5"/><circle cx="9" cy="7" r="1.5"/><circle cx="15" cy="15" r="1.5"/><circle cx="21" cy="5" r="1.5"/></svg></button>
        <button type="button" aria-label="Polyline com preços" title="Polyline com preços: clique para adicionar pontos; botão direito, clique duplo ou Enter para finalizar; Esc cancela" aria-pressed={drawingTool === 'polyline_price'} onClick={() => { setMarkingOptions(false); clearSelection(); setDrawingTool((current) => current === 'polyline_price' ? null : 'polyline_price'); }}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 17 9 7 15 15 21 5"/><circle cx="3" cy="17" r="1.5"/><circle cx="9" cy="7" r="1.5"/><circle cx="15" cy="15" r="1.5"/><circle cx="21" cy="5" r="1.5"/><text x="16" y="23" style={{ fill: 'currentColor', stroke: 'none', fontSize: '10px', fontWeight: 700 }}>$</text></svg></button>
        <button type="button" aria-label="Linha de tendência" title="Linha de tendência: clique em dois pontos do gráfico" aria-pressed={drawingTool === 'trend'} onClick={() => { setMarkingOptions(false); clearSelection(); setDrawingTool((current) => current === 'trend' ? null : 'trend'); }}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 19 20 5"/><circle cx="4" cy="19" r="1.5"/><circle cx="20" cy="5" r="1.5"/></svg></button>
        <button type="button" aria-label="Suporte e resistência" title="Linha horizontal: clique no preço desejado" aria-pressed={drawingTool === 'horizontal'} onClick={() => { setMarkingOptions(false); clearSelection(); setDrawingTool((current) => current === 'horizontal' ? null : 'horizontal'); }}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 12h18"/><circle cx="12" cy="12" r="1.5"/></svg></button>
        <button type="button" aria-label="Retângulo com variação percentual" title="Retângulo: clique em dois pontos do gráfico" aria-pressed={drawingTool === 'rectangle'} onClick={() => { setMarkingOptions(false); clearSelection(); setDrawingTool((current) => current === 'rectangle' ? null : 'rectangle'); }}><svg viewBox="0 0 24 24" aria-hidden="true"><rect x="4" y="6" width="16" height="12" rx="1"/><path d="m9 15 6-6"/><circle cx="9" cy="9" r=".8"/><circle cx="15" cy="15" r=".8"/></svg></button>
        <button type="button" aria-label="Retração de Fibonacci" title="Retração de Fibonacci: clique em dois pontos do gráfico" aria-pressed={drawingTool === 'fibonacci'} onClick={() => { setMarkingOptions(false); clearSelection(); setDrawingTool((current) => current === 'fibonacci' ? null : 'fibonacci'); }}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 5h16M7 9h13M4 12h16M7 15h13M4 19h16"/></svg></button>
        </div>
        <button type="button" className="timezone-trigger" aria-label="Escolher fuso horário" title={timeZone === 'UTC' ? 'Deribit · UTC' : 'Brasil · Brasília / Rio de Janeiro'} onClick={() => timezoneDialog.current?.showModal()}><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg></button>
      </aside>
      {layout.drawings.filter(item => selectedDrawingIds.includes(item.id)).length > 0 && (() => {
        const selectedDrawings = layout.drawings.filter(item => selectedDrawingIds.includes(item.id));
        const selected = selectedDrawings[0];
        const selectedSet = new Set(selectedDrawingIds);
        const common = <K extends keyof Drawing>(key: K): Drawing[K] | undefined => selectedDrawings.every(item => item[key] === selectedDrawings[0][key]) ? selectedDrawings[0][key] : undefined;
        const commonColor = common('color');
        const commonOpacity = common('opacity');
        const commonWidth = common('line_width');
        const commonStyle = common('line_style');
        const change = (patch: Partial<Drawing>, group?: string) => { updateDrawings(drawings => drawings.map(item => selectedSet.has(item.id) ? { ...item, ...patch } : item), group); };
        return <div className="drawing-settings" role="toolbar" aria-label="Configurações do desenho" style={{ transform: `translate(calc(-50% + ${toolbarOffset.x}px), ${toolbarOffset.y}px)` }} onPointerDown={event => event.stopPropagation()} onKeyDown={event => { if (event.key === 'Escape') { event.stopPropagation(); setLineMenuOpen(false); setColorMenuOpen(false); } }}>
          <span className="drawing-settings-drag" aria-label="Arrastar barra de configurações" title="Arrastar barra de configurações" onPointerDown={event => { if (event.button !== 0) return; event.preventDefault(); toolbarDrag.current = { pointerId: event.pointerId, x: event.clientX, y: event.clientY, offsetX: toolbarOffset.x, offsetY: toolbarOffset.y }; event.currentTarget.setPointerCapture(event.pointerId); }} onPointerMove={event => { const drag = toolbarDrag.current; if (drag?.pointerId === event.pointerId) setToolbarOffset({ x: drag.offsetX + event.clientX - drag.x, y: drag.offsetY + event.clientY - drag.y }); }} onPointerUp={event => { if (toolbarDrag.current?.pointerId === event.pointerId) toolbarDrag.current = null; }} onPointerCancel={() => { toolbarDrag.current = null; }}><svg viewBox="0 0 8 16" aria-hidden="true"><circle cx="2" cy="3" r="1"/><circle cx="6" cy="3" r="1"/><circle cx="2" cy="8" r="1"/><circle cx="6" cy="8" r="1"/><circle cx="2" cy="13" r="1"/><circle cx="6" cy="13" r="1"/></svg></span>
          <div className="drawing-color-menu">
            <button type="button" className="drawing-color-trigger" aria-label="Cor do desenho" title={commonColor ? 'Cor do desenho' : 'Seleção com cores diferentes; escolha uma cor para padronizar'} aria-haspopup="dialog" aria-expanded={colorMenuOpen} onClick={() => { setColorMenuOpen(open => !open); setLineMenuOpen(false); }}><span style={{ background: commonColor ?? 'linear-gradient(135deg, #ff0000 0 25%, #ffff00 25% 50%, #00ff00 50% 75%, #0080ff 75%)' }} /></button>
            {colorMenuOpen && <div className="drawing-color-panel" role="dialog" aria-label="Paleta de cores">
              <div className="drawing-color-swatches" aria-label="Cores">{drawingColors.map(color => <button key={color} type="button" aria-label={`Cor ${color}`} aria-pressed={commonColor?.toLowerCase() === color} title={color} style={{ backgroundColor: color }} onClick={() => change({ color })} />)}</div>
              <div className="drawing-gray-swatches" aria-label="Tons de cinza">{grayColors.map(color => <button key={color} type="button" aria-label={`Cor ${color}`} aria-pressed={commonColor?.toLowerCase() === color} title={color} style={{ backgroundColor: color }} onClick={() => change({ color })} />)}</div>
              <label className="drawing-opacity"><span>{commonOpacity === undefined ? 'Opacidade · mista' : 'Opacidade'}</span><input type="range" aria-label="Opacidade dos desenhos selecionados" min="0" max="100" step="1" value={commonOpacity ?? selected.opacity ?? 100} onPointerDown={() => { opacityGroup.current = crypto.randomUUID(); }} onPointerUp={() => { opacityGroup.current = undefined; }} onPointerCancel={() => { opacityGroup.current = undefined; }} onBlur={() => { opacityGroup.current = undefined; }} onChange={event => change({ opacity: Number(event.target.value) }, opacityGroup.current)} /><input type="number" aria-label="Opacidade em porcentagem" min="0" max="100" step="1" value={commonOpacity ?? ''} onChange={event => { const value = event.target.valueAsNumber; if (Number.isFinite(value)) change({ opacity: Math.min(100, Math.max(0, Math.round(value))) }); }} /><span>%</span></label>
            </div>}
          </div>
          <label className="drawing-select" title={commonWidth === undefined ? 'Espessuras diferentes; escolha uma para padronizar' : `Espessura: ${commonWidth} px`}><svg viewBox="0 0 20 18" aria-hidden="true"><path d="M2 3h16" strokeWidth="1"/><path d="M2 9h16" strokeWidth="2"/><path d="M2 15h16" strokeWidth="3"/></svg><select aria-label="Espessura da linha" value={commonWidth ?? ''} onChange={event => change({ line_width: Number(event.target.value) })}><option value="" disabled>Mista</option>{[0.5,1,2,3,4,5,6].map(width => <option key={width} value={width}>{width === 0.5 ? '0,5' : width} px</option>)}</select></label>
          <div className="drawing-line-menu">
            <button type="button" className="drawing-line-trigger" aria-label="Tipo de linha" aria-haspopup="menu" aria-expanded={lineMenuOpen} title="Tipo de linha" onClick={() => { setLineMenuOpen(open => !open); setColorMenuOpen(false); }}><svg viewBox="0 0 20 18" aria-hidden="true"><path d="M2 6h16"/><path d="M2 12h16" strokeDasharray="3 2"/></svg></button>
            {lineMenuOpen && <div className="drawing-line-options" role="menu" aria-label="Tipos de linha">{lineStyles.map(style => <button key={style.value} type="button" role="menuitemradio" aria-checked={commonStyle === style.value} aria-label={style.label} title={style.label} onClick={() => { change({ line_style: style.value }); setLineMenuOpen(false); }}><svg viewBox="0 0 64 12" aria-hidden="true"><path d="M3 6h58" strokeDasharray={style.dash}/></svg></button>)}</div>}
          </div>
          {selectedDrawings.some(item => item.tool === 'fibonacci') && (['left', 'right'] as const).map(align => <button key={align} type="button" className="fibonacci-align" aria-label={`Alinhar valores de Fibonacci à ${align === 'left' ? 'esquerda' : 'direita'}`} title={`Alinhar valores de Fibonacci à ${align === 'left' ? 'esquerda' : 'direita'}`} aria-pressed={selectedDrawings.filter(item => item.tool === 'fibonacci').every(item => (item.fibonacci_label_align ?? 'left') === align)} onClick={() => updateDrawings(drawings => drawings.map(item => selectedSet.has(item.id) && item.tool === 'fibonacci' ? { ...item, fibonacci_label_align: align } : item))}><svg viewBox="0 0 20 18" aria-hidden="true"><path d={align === 'left' ? 'M16 9H4m0 0 4-4M4 9l4 4' : 'M4 9h12m0 0-4-4m4 4-4 4'} /></svg></button>)}
          <button type="button" aria-label="Excluir desenho" title="Excluir desenho" onClick={deleteSelected}><svg className="drawing-delete-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M9 7V4h6v3m3 0-1 13H7L6 7m4 3v7m4-7v7"/></svg></button>
        </div>;
      })()}
      <BtcChart onDeleteOptionPoint={(id) => { setOptionPoints(points => points.filter(point => point.id !== id)); setSelectedId(current => current === id ? null : current); }} markingOptions={markingOptions} optionPoints={activeOptionPoints} onOptionPoint={addOptionPoint} onPolylineCards={(points, drawingId) => { addPolylineToPlotSet(drawingId); addOptionPoints(points); }} onMovePolylineCards={movePolylineCards} onMoveOptionPoint={moveOptionPoint} onMoveOptionBox={(id, boxOffset) => setOptionPoints(points => points.map(point => point.id === id ? { ...point, boxOffset } : point))} savedCanvasViews={layout.canvas_views} canvasViewsReady={layoutLoaded} onCanvasViewsChange={canvas_views => updateLayout(current => JSON.stringify(current.canvas_views ?? {}) === JSON.stringify(canvas_views) ? {} : { canvas_views })} selectedId={selectedId} selectedDrawingIds={selectedDrawingIds} onSelect={selectItem} data={data} resolution={resolution} timeZone={timeZone} onOlder={older} drawingTool={drawingTool} onDrawingComplete={() => setDrawingTool(null)} drawings={activeDrawings} onDrawingsChange={updateDrawings} historyAction={historyAction} />
      <div className="status-indicators" aria-label="Status das conexões">
      {layoutMessage && <span className="layout-status" role="status">{layoutMessage}{layoutMessage === 'Não foi possível carregar o layout.' && <button type="button" onClick={retryLoad}>Tentar novamente</button>}</span>}
      {optionSummaryError && <span className="option-feed-status" role="status" title={optionSummaryError}>{optionSummaryError}</span>}
      <span tabIndex={0} className={`connection ${connection}`} title={`${connection === 'live' ? 'Ao vivo · Deribit' : connection === 'waiting' ? 'Conectando à Deribit' : 'Desconectado · tentando reconectar'} — ${connection === 'live' && lastUpdate ? `Última atualização recebida: ${stamp(lastUpdate / 1000, timeZone)} ${timeZone === 'UTC' ? 'UTC' : 'Brasília'}` : page ? `Referência: ${stamp(page.last_closed_end, timeZone)} ${timeZone === 'UTC' ? 'UTC' : 'Brasília'}` : 'Aguardando dados'}`}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 18V6m0 12h18M6 14l4-4 3 3 6-7"/></svg><span className="status-text">{connection === 'live' ? 'Ao vivo · Deribit' : connection === 'waiting' ? 'Conectando à Deribit' : 'Desconectado · tentando reconectar'}</span></span>
      </div>
      {(loading || error) && <div className="overlay" role="status">{loading ? 'Carregando histórico…' : <><span>{error}</span><button onClick={() => setRetry((value) => value + 1)}>Tentar novamente</button></>}</div>}
    </section>
    <dialog ref={timezoneDialog} className="timezone-dialog" aria-labelledby="timezone-title">
      <h2 id="timezone-title">Fuso horário</h2>
      <button type="button" aria-pressed={timeZone === 'UTC'} onClick={() => { updateLayout({ time_zone: 'UTC' }); timezoneDialog.current?.close(); }}>Deribit · UTC</button>
      <button type="button" aria-pressed={timeZone === 'America/Sao_Paulo'} onClick={() => { updateLayout({ time_zone: 'America/Sao_Paulo' }); timezoneDialog.current?.close(); }}>Brasil · Brasília / Rio de Janeiro</button>
      <form method="dialog"><button type="submit">Fechar</button></form>
    </dialog>
    </>}
    </div>
    <aside id="monitor-sidebar" className="monitor-sidebar" aria-label="Monitor" aria-hidden={!monitorOpen}>
      <section className="monitor-sidebar-panel" aria-labelledby="monitor-sidebar-title">
        <header className="chat-sidebar-header"><h2 id="monitor-sidebar-title">Monitor</h2><div className="monitor-header-actions"><button type="button" aria-label="Adicionar item ao monitor" title="Adicionar item" tabIndex={monitorOpen ? 0 : -1} onClick={() => monitorDialog.current?.showModal()}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg></button><button type="button" aria-label="Fechar monitor" title="Fechar monitor" tabIndex={monitorOpen ? 0 : -1} onClick={() => setMonitorOpen(false)}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m6 6 12 12M18 6 6 18"/></svg></button></div></header>
        <div className="monitor-sidebar-body">
          {monitorItems.length ? <ul className="monitor-items">{monitorItems.map(item => <li key={item.id}><span>{item.name}</span><button type="button" aria-label={`Remover ${item.name}`} title="Remover item" tabIndex={monitorOpen ? 0 : -1} onClick={() => setMonitorItems(items => items.filter(value => value.id !== item.id))}>×</button></li>)}</ul> : <p className="monitor-empty">Nenhum item adicionado.</p>}
        </div>
      </section>
    </aside>
    <dialog ref={monitorDialog} className="monitor-dialog" aria-labelledby="monitor-dialog-title" onClose={() => setMonitorItem('')}>
      <form className="monitor-add" onSubmit={event => { event.preventDefault(); const name = monitorItem.trim(); if (!name) return; setMonitorItems(items => [...items, { id: crypto.randomUUID(), name }]); monitorDialog.current?.close(); }}>
        <h2 id="monitor-dialog-title">Adicionar item</h2>
        <label htmlFor="monitor-item-name">Nome do item</label>
        <input id="monitor-item-name" value={monitorItem} onChange={event => setMonitorItem(event.target.value)} placeholder="Nome do item" maxLength={120} autoFocus />
        <div className="monitor-dialog-actions"><button type="button" onClick={() => monitorDialog.current?.close()}>Cancelar</button><button type="submit" disabled={!monitorItem.trim()}>Adicionar</button></div>
      </form>
    </dialog>
    <aside id="chat-sidebar" className="chat-sidebar" aria-label="Chat" aria-hidden={!chatOpen} style={chatOpen ? { flexBasis: chatWidth } : undefined}>
      <div className="chat-resize-handle" role="separator" aria-orientation="vertical" aria-label="Redimensionar painel do chat" aria-valuemin={chatWidthMin} aria-valuemax={chatWidthMax} aria-valuenow={Math.round(chatWidth)} tabIndex={chatOpen ? 0 : -1} onPointerDown={event => { if (!chatOpen || event.button !== 0) return; event.preventDefault(); chatResizeStart.current = { pointerId: event.pointerId, x: event.clientX, width: event.currentTarget.parentElement?.getBoundingClientRect().width ?? chatWidth }; setChatResizing(true); event.currentTarget.setPointerCapture(event.pointerId); }} onPointerMove={event => { const start = chatResizeStart.current; if (start?.pointerId === event.pointerId) resizeChatWidth(start.width + start.x - event.clientX); }} onPointerUp={event => { if (chatResizeStart.current?.pointerId === event.pointerId) { chatResizeStart.current = null; setChatResizing(false); } }} onPointerCancel={() => { chatResizeStart.current = null; setChatResizing(false); }} onLostPointerCapture={() => { chatResizeStart.current = null; setChatResizing(false); }} onKeyDown={event => { if (event.key === 'ArrowLeft') { event.preventDefault(); resizeChatWidth(chatWidth + 20); } else if (event.key === 'ArrowRight') { event.preventDefault(); resizeChatWidth(chatWidth - 20); } else if (event.key === 'Home') { event.preventDefault(); resizeChatWidth(chatWidthMin); } else if (event.key === 'End') { event.preventDefault(); resizeChatWidth(chatWidthMax); } }} />
      <section className="chat-sidebar-panel" aria-labelledby="chat-sidebar-title">
        <header className="chat-sidebar-header"><h2 id="chat-sidebar-title">Chat</h2><button type="button" aria-label="Fechar chat" title="Fechar chat" tabIndex={chatOpen ? 0 : -1} onClick={() => setChatOpen(false)}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m6 6 12 12M18 6 6 18"/></svg></button></header>
        <div className="chat-sidebar-body"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 11.5a7.5 7.5 0 0 1-7.5 7.5 8 8 0 0 1-3.5-.8L4 20l1.2-4.1A7.5 7.5 0 1 1 20 11.5Z"/><path d="M8 11.5h.01M12 11.5h.01M16 11.5h.01"/></svg><span>O chat ficará aqui.</span></div>
      </section>
    </aside>
      <nav className="sidebar-tools" aria-label="Ferramentas">
        <button type="button" className={`backtest-nav${backtestOpen ? ' active' : ''}`} aria-label="Backtest" title="Backtest" aria-current={backtestOpen ? 'page' : undefined} onClick={() => setBacktestOpen(open => !open)}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 19V5M4 19h16"/><path d="M7 15l4-4 3 2 5-6"/><path d="M16 7h3v3"/></svg></button>
        <button type="button" className={`header-tool${monitorOpen ? ' active' : ''}`} aria-label="Monitor" title="Monitor" aria-expanded={monitorOpen} aria-controls="monitor-sidebar" onClick={() => setMonitorOpen(open => !open)}><svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="18" height="13" rx="1.5"/><path d="M8 21h8M12 17v4"/></svg></button>
        <button type="button" className={`header-tool${chatOpen ? ' active' : ''}`} aria-label="Chat" title="Chat" aria-expanded={chatOpen} aria-controls="chat-sidebar" onClick={() => setChatOpen(open => !open)}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 11.5a7.5 7.5 0 0 1-7.5 7.5 8 8 0 0 1-3.5-.8L4 20l1.2-4.1A7.5 7.5 0 1 1 20 11.5Z"/><path d="M8 11.5h.01M12 11.5h.01M16 11.5h.01"/></svg></button>
        <div className="toolbar-separator" aria-hidden="true" />
      </nav>
    </div>
  </main>;
}

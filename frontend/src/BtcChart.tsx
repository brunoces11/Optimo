import { useEffect, useRef, useState } from 'react';
import { CandlestickSeries, HistogramSeries, LineSeries, ColorType, createChart, CrosshairMode, TickMarkType, type ISeriesApi, type Time, type UTCTimestamp } from 'lightweight-charts';
import type { CanvasView, ChartCandle, Drawing, DrawingTool, Resolution } from './api';
import type { OptionPoint, OptionPointDraft } from './optionPoints';
import { BUCKETS } from './live';
import { formatBtc } from './formatBtc';

const priceFormatter = new Intl.NumberFormat('pt-BR', { maximumFractionDigits: 0 });
const optionPriceFormatter = new Intl.NumberFormat('pt-BR', { maximumFractionDigits: 8 });
const groupContractsByExpiry = <T extends { expiration_timestamp?: number }>(contracts: T[]) => contracts.reduce((groups, contract) => {
  const timestamp = typeof contract.expiration_timestamp === 'number' && Number.isFinite(contract.expiration_timestamp) ? contract.expiration_timestamp : null;
  const group = groups.find(item => item.timestamp === timestamp);
  if (group) group.contracts.push(contract);
  else groups.push({ timestamp, contracts: [contract] });
  return groups;
}, [] as { timestamp: number | null; contracts: T[] }[]).sort((a, b) => a.timestamp === null ? 1 : b.timestamp === null ? -1 : a.timestamp - b.timestamp);
const selectedDrawingColor = (color: string) => {
  const hex = color.replace(/^#/, '');
  const normalized = hex.length === 3 ? [...hex].map(value => value + value).join('') : hex;
  const red = Number.parseInt(normalized.slice(0, 2), 16);
  const green = Number.parseInt(normalized.slice(2, 4), 16);
  const blue = Number.parseInt(normalized.slice(4, 6), 16);
  const isYellow = normalized.length === 6 && Number.isFinite(red) && red >= 180 && green >= 120 && blue <= 100 && Math.abs(red - green) < 100;
  return isYellow || color.toLowerCase() === '#ffd54f' ? '#ff8c00' : '#ffd54f';
};

type Anchor = { time: number; price: number };
const isPolyline = (tool: DrawingTool | null): tool is 'polyline' | 'polyline_price' => tool === 'polyline' || tool === 'polyline_price';
type Projection = { id: string; tool: DrawingTool; x1: number; y1: number; x2: number; y2: number; width: number; height: number; change: number | null; points?: ({ x: number; y: number } | null)[] };
type Props = { onDeleteOptionPoint: (id: string) => void; markingOptions: boolean; optionPoints: OptionPoint[]; onOptionPoint: (point: OptionPointDraft) => void; onPolylineCards?: (points: OptionPointDraft[], drawingId: string) => void; onMovePolylineCards?: (id: string, points: (OptionPointDraft | null)[]) => void; onMoveOptionPoint: (id: string, point: OptionPointDraft) => void; onMoveOptionBox?: (id: string, offset: { x: number; y: number }) => void; savedCanvasViews?: Partial<Record<Resolution, CanvasView>>; canvasViewsReady?: boolean; onCanvasViewsChange?: (views: Partial<Record<Resolution, CanvasView>>) => void; data: ChartCandle[]; resolution: Resolution; timeZone: string; onOlder: () => void; drawingTool: DrawingTool | null; onDrawingComplete: () => void; drawings: Drawing[]; onDrawingsChange: (update: (drawings: Drawing[]) => Drawing[]) => void; selectedId: string | null; selectedDrawingIds: string[]; onSelect: (id: string | null, additive?: boolean) => void; historyAction?: number };

function timeCoordinate(scale: ReturnType<ReturnType<typeof createChart>['timeScale']>, candles: ChartCandle[], time: number, futureStep?: number): number | null {
  if (candles.length < 2) return null;
  let low = 0, high = candles.length - 1;
  while (low < high) { const mid = Math.floor((low + high) / 2); if (candles[mid].time < time) low = mid + 1; else high = mid; }
  const right = Math.max(1, low), left = right - 1;
  const last = candles[candles.length - 1];
  const logical = futureStep && time > last.time ? candles.length - 1 + (time - last.time) / futureStep
    : left + (time - candles[left].time) / (candles[right].time - candles[left].time);
  const index = Math.floor(logical), fraction = logical - index;
  const x = scale.logicalToCoordinate(index as import('lightweight-charts').Logical);
  if (x === null || fraction === 0) return x;
  const next = scale.logicalToCoordinate((index + 1) as import('lightweight-charts').Logical);
  return next === null ? null : x + fraction * (next - x);
}

export default function BtcChart({ onDeleteOptionPoint, markingOptions, optionPoints = [], onOptionPoint, onPolylineCards, onMovePolylineCards, onMoveOptionPoint, onMoveOptionBox, savedCanvasViews, canvasViewsReady = true, onCanvasViewsChange, data, resolution, timeZone, onOlder, drawingTool, onDrawingComplete, drawings, onDrawingsChange, selectedId, selectedDrawingIds, onSelect, historyAction }: Props) {
  const container = useRef<HTMLDivElement>(null);
  const pointBoxes = useRef(new Map<string, HTMLDivElement>());
  const [spacePan, setSpacePan] = useState(false);
  const [panDragging, setPanDragging] = useState(false);
  const panGesture = useRef<{ pointer: number; mode: 'space' | 'right'; x: number; y: number; width: number; height: number; time: { from: number; to: number }; price: { from: number; to: number } } | null>(null);
  const toolRef = useRef(drawingTool);
  const completeRef = useRef(onDrawingComplete);
  const draft = useRef<Anchor | null>(null);
  const polylineDraft = useRef<Anchor[]>([]);
  const finishPolyline = useRef<() => void>(() => {});
  const [preview, setPreview] = useState<Drawing | null>(null);
  const [moving, setMoving] = useState<Drawing | null>(null);
  const [selectedHandle, setSelectedHandle] = useState<{ id: string; handle: string } | null>(null);
  const movingRef = useRef<Drawing | null>(null);
  const svgRef = useRef<SVGSVGElement>(null);
  const gesture = useRef<{ pointer: number; startX: number; startY: number; original: Drawing; handle: string } | null>(null);
  const createGesture = useRef<{ pointer: number; x: number; y: number } | null>(null);
  const drawingsRef = useRef(drawings);
  const dataForDrawings = useRef(data);
  const resolutionRef = useRef(resolution);
  resolutionRef.current = resolution;
  const futureSeriesRef = useRef<ISeriesApi<'Line'> | null>(null);
  const volumeSeriesRef = useRef<ISeriesApi<'Histogram'> | null>(null);
  const volumeHeight = useRef(0.10);
  const futureEnd = useRef(0);
  const extendFuture = useRef<(to?: number) => void>(() => {});
  const lastPriceRange = useRef<{ from: number; to: number } | null>(null);
  const frozeFuturePrice = useRef(false);
  const [projected, setProjected] = useState<Projection[]>([]);
  const pointsRef = useRef(optionPoints);
  const [projectedPoints, setProjectedPoints] = useState<{ id: string; x: number; y: number; left: number; top: number; width: number; height: number }[]>([]);
  const [pointBoxOffsets, setPointBoxOffsets] = useState<Record<string, { x: number; y: number }>>({});
  const pointBoxOffsetsRef = useRef<Record<string, { x: number; y: number }>>({});
  const setBoxOffset = (id: string, offset: { x: number; y: number }) => { pointBoxOffsetsRef.current = { ...pointBoxOffsetsRef.current, [id]: offset }; setPointBoxOffsets(pointBoxOffsetsRef.current); };
  const pointBoxDrag = useRef<{ id: string; pointer: number; x: number; y: number; offsetX: number; offsetY: number } | null>(null);
  const [selectedAnchorId, setSelectedAnchorId] = useState<string | null>(null);
  const anchorDrag = useRef<{ id: string; pointer: number; x: number; y: number; boxLeft: number; boxTop: number; offsetX: number; offsetY: number; moved: boolean } | null>(null);
  const anchorPreview = useRef<{ id: string; point: OptionPointDraft } | null>(null);
  const [pointOrder, setPointOrder] = useState<Record<string, number>>({});
  pointsRef.current = optionPoints;
  toolRef.current = drawingTool;
  drawingsRef.current = drawings;
  completeRef.current = onDrawingComplete;
  dataForDrawings.current = data;
  useEffect(() => { draft.current = null; polylineDraft.current = []; setPreview(null); createGesture.current = null; }, [drawingTool]);
  useEffect(() => { draft.current = null; polylineDraft.current = []; setPreview(null); createGesture.current = null; gesture.current = null; movingRef.current = null; setMoving(null); }, [historyAction]);
  useEffect(() => {
    const down = (event: KeyboardEvent) => {
      if (event.code !== 'Space' || event.ctrlKey || event.altKey || event.metaKey) return;
      const target = event.target;
      if (target instanceof window.HTMLElement && (target.isContentEditable || target.closest('input, textarea, select, [contenteditable="true"], .option-point-content'))) return;
      event.preventDefault();
      setSpacePan(true);
    };
    const up = (event: KeyboardEvent) => { if (event.code === 'Space') setSpacePan(false); };
    const blur = () => { setSpacePan(false); panGesture.current = null; setPanDragging(false); };
    window.addEventListener('keydown', down);
    window.addEventListener('keyup', up);
    window.addEventListener('blur', blur);
    return () => { window.removeEventListener('keydown', down); window.removeEventListener('keyup', up); window.removeEventListener('blur', blur); };
  }, []);
  useEffect(() => {
    const cancel = (event: KeyboardEvent) => {
      if (event.key === 'Enter' && isPolyline(toolRef.current) && polylineDraft.current.length >= 2 && !(event.target instanceof window.Element && event.target.closest('input, textarea, select, [contenteditable="true"]'))) {
        finishPolyline.current(); event.preventDefault();
      }
      if (event.key === 'Escape') { draft.current = null; polylineDraft.current = []; setPreview(null); movingRef.current = null; setMoving(null); gesture.current = null; createGesture.current = null; setSelectedHandle(null); if (toolRef.current) completeRef.current(); else onSelect(null); }
    };
    window.addEventListener('keydown', cancel);
    return () => window.removeEventListener('keydown', cancel);
  }, [onSelect, onDrawingsChange]);
  const chartRef = useRef<ReturnType<typeof createChart> | null>(null);
  const seriesRef = useRef<ISeriesApi<'Candlestick'> | null>(null);
  const canvasViews = useRef(new Map<Resolution, CanvasView>());
  const canvasViewsHydrated = useRef(false);
  const canvasSaveTimer = useRef<number | undefined>();
  const canvasChangeRef = useRef(onCanvasViewsChange);
  canvasChangeRef.current = onCanvasViewsChange;
  useEffect(() => {
    if (!canvasViewsReady || canvasViewsHydrated.current) return;
    for (const [key, view] of Object.entries(savedCanvasViews ?? {})) {
      if (view && Number.isFinite(view.time?.from) && Number.isFinite(view.time?.to) && view.time.from < view.time.to && Number.isFinite(view.price?.from) && Number.isFinite(view.price?.to) && view.price.from < view.price.to) canvasViews.current.set(key as Resolution, view);
    }
    canvasViewsHydrated.current = true;
  }, [canvasViewsReady, savedCanvasViews]);
  useEffect(() => {
    const save = () => { if (canvasSaveTimer.current !== undefined) { window.clearTimeout(canvasSaveTimer.current); canvasSaveTimer.current = undefined; canvasChangeRef.current?.(Object.fromEntries(canvasViews.current)); } };
    window.addEventListener('pagehide', save);
    return () => { window.removeEventListener('pagehide', save); save(); };
  }, []);
  const chartResolution = useRef(resolution);
  const onOlderRef = useRef(onOlder);
  const previous = useRef<{ resolution: string; first: number; length: number; data?: ChartCandle[]; firstItem?: ChartCandle; lastItem?: ChartCandle; penultimateItem?: ChartCandle }>({ resolution: '', first: 0, length: 0 });
  const rememberCanvasView = (key: Resolution, time: { from: Time; to: Time } | null, price: { from: number; to: number } | null, logical: { from: number; to: number } | null) => {
    if (!canvasViewsHydrated.current || !time || typeof time.from !== 'number' || typeof time.to !== 'number' || time.from >= time.to || !price || !Number.isFinite(price.from) || !Number.isFinite(price.to) || price.from >= price.to) return;
    const old = previous.current;
    const view: CanvasView = { time: { from: time.from, to: time.to }, price: { from: price.from, to: price.to }, ...(logical && old.lastItem && old.length ? { logical: { anchor: old.lastItem.time, from: logical.from - old.length + 1, to: logical.to - old.length + 1 } } : {}) };
    if (JSON.stringify(canvasViews.current.get(key)) === JSON.stringify(view)) return;
    canvasViews.current.set(key, view);
    window.clearTimeout(canvasSaveTimer.current);
    canvasSaveTimer.current = window.setTimeout(() => { canvasSaveTimer.current = undefined; canvasChangeRef.current?.(Object.fromEntries(canvasViews.current)); }, 500);
  };
  const rememberCanvasRef = useRef(rememberCanvasView);
  rememberCanvasRef.current = rememberCanvasView;
  onOlderRef.current = onOlder;

  useEffect(() => {
    if (!container.current) return;
    const element = container.current;
    const chart = createChart(element, {
      autoSize: true,
      crosshair: { mode: CrosshairMode.Normal },
      layout: { background: { type: ColorType.Solid, color: '#0c1016' }, textColor: '#8e9aaa', attributionLogo: false },
      grid: { vertLines: { color: '#151d28' }, horzLines: { color: '#151d28' } },
      rightPriceScale: { borderColor: '#26303d' },
      timeScale: { borderColor: '#26303d', timeVisible: true },
      localization: { locale: 'pt-BR', priceFormatter: (price: number) => priceFormatter.format(price) },
    });
    const series = chart.addSeries(CandlestickSeries, { upColor: '#26a69a', downColor: '#ef5350', borderVisible: false, wickUpColor: '#26a69a', wickDownColor: '#ef5350' });
    const volume = chart.addSeries(HistogramSeries, {
      priceScaleId: 'volume', priceFormat: { type: 'volume' },
      priceLineVisible: false, lastValueVisible: false,
    });
    chart.priceScale('volume').applyOptions({ scaleMargins: { top: 1 - volumeHeight.current, bottom: 0 }, borderColor: '#26303d' });
    volumeSeriesRef.current = volume;
    let volumeDrag: { pointer: number; y: number; height: number; paneHeight: number; canvas: HTMLCanvasElement } | null = null;
    const isVolumeAxis = (event: PointerEvent | MouseEvent) => {
      if (!(event.target instanceof window.HTMLCanvasElement)) return false;
      const bounds = element.getBoundingClientRect(), pane = chart.paneSize();
      const x = event.clientX - bounds.left, y = event.clientY - bounds.top;
      return x >= pane.width && x < pane.width + chart.priceScale('right').width() && y >= pane.height * 0.85 && y < pane.height;
    };
    const startVolumeDrag = (event: PointerEvent) => {
      if (event.button !== 0 || !isVolumeAxis(event)) return;
      const canvas = event.target as HTMLCanvasElement;
      volumeDrag = { pointer: event.pointerId, y: event.clientY, height: volumeHeight.current, paneHeight: chart.paneSize().height, canvas };
      event.preventDefault(); event.stopImmediatePropagation();
      canvas.setPointerCapture(event.pointerId);
    };
    const moveVolumeDrag = (event: PointerEvent) => {
      if (!volumeDrag || volumeDrag.pointer !== event.pointerId) return;
      event.preventDefault(); event.stopImmediatePropagation();
      volumeHeight.current = Math.max(0.025, Math.min(0.45, volumeDrag.height + (volumeDrag.y - event.clientY) / volumeDrag.paneHeight));
      chart.priceScale('volume').applyOptions({ scaleMargins: { top: 1 - volumeHeight.current, bottom: 0 } });
    };
    const endVolumeDrag = (event: PointerEvent) => {
      if (!volumeDrag || volumeDrag.pointer !== event.pointerId) return;
      event.stopImmediatePropagation();
      if (volumeDrag.canvas.hasPointerCapture(event.pointerId)) volumeDrag.canvas.releasePointerCapture(event.pointerId);
      volumeDrag = null;
    };
    const blockVolumeDoubleClick = (event: MouseEvent) => {
      if (isVolumeAxis(event)) { event.preventDefault(); event.stopImmediatePropagation(); }
    };
    let horizontalScaleDrag: { pointer: number; canvas: HTMLCanvasElement; left: number; width: number; startX: number; spacing: number; price: { from: number; to: number } | null; started: boolean } | null = null;
    const endHorizontalScale = () => {
      const active = horizontalScaleDrag;
      horizontalScaleDrag = null;
      if (active?.canvas.hasPointerCapture(active.pointer)) active.canvas.releasePointerCapture(active.pointer);
    };
    const startHorizontalScale = (event: PointerEvent) => {
      if (event.button !== 0 || !event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || !(event.target instanceof window.HTMLCanvasElement) || document.body.classList.contains('target-mode-enabled')) return;
      const bounds = element.getBoundingClientRect(), pane = chart.paneSize();
      const x = event.clientX - bounds.left, y = event.clientY - bounds.top;
      if (x < 0 || x >= pane.width || y < 0 || y >= pane.height || !chart.timeScale().getVisibleLogicalRange()) return;
      const canvas = event.target;
      horizontalScaleDrag = { pointer: event.pointerId, canvas, left: bounds.left, width: pane.width, startX: x, spacing: chart.timeScale().options().barSpacing, price: chart.priceScale('right').getVisibleRange(), started: false };
      event.preventDefault(); event.stopImmediatePropagation();
      canvas.setPointerCapture(event.pointerId);
    };
    const moveHorizontalScale = (event: PointerEvent) => {
      const active = horizontalScaleDrag;
      if (!active || active.pointer !== event.pointerId) return;
      event.preventDefault(); event.stopImmediatePropagation();
      if (!event.altKey || !(event.buttons & 1)) { endHorizontalScale(); return; }
      const x = Math.max(0, Math.min(active.width, event.clientX - active.left));
      const distance = active.width - x, startDistance = active.width - active.startX;
      if (!distance || !startDistance || (x === active.startX && !active.started)) return;
      if (!active.started) {
        if (active.price) {
          const scale = chart.priceScale('right');
          frozeFuturePrice.current = false;
          scale.setAutoScale(false);
          scale.setVisibleRange(active.price);
        }
        active.started = true;
      }
      chart.timeScale().applyOptions({ barSpacing: active.spacing * distance / startDistance });
    };
    const finishHorizontalScale = (event: PointerEvent) => {
      if (horizontalScaleDrag?.pointer !== event.pointerId) return;
      event.preventDefault(); event.stopImmediatePropagation(); endHorizontalScale();
    };
    const cancelHorizontalScaleOnKey = (event: KeyboardEvent) => { if (event.key === 'Alt') endHorizontalScale(); };
    element.addEventListener('pointerdown', startHorizontalScale, true);
    element.addEventListener('pointermove', moveHorizontalScale, true);
    element.addEventListener('pointerup', finishHorizontalScale, true);
    element.addEventListener('pointercancel', finishHorizontalScale, true);
    window.addEventListener('keyup', cancelHorizontalScaleOnKey);
    window.addEventListener('blur', endHorizontalScale);
    const zoomPriceWithWheel = (event: WheelEvent) => {
      if (!event.deltaY) return;
      const target = event.target;
      const drawingOverlay = target instanceof window.Element && target.closest('.drawing-layer');
      if (drawingOverlay) {
        const timeScale = chart.timeScale();
        const logicalRange = timeScale.getVisibleLogicalRange();
        if (logicalRange) {
          const bounds = element.getBoundingClientRect();
          const pointerLogical = timeScale.coordinateToLogical(event.clientX - bounds.left);
          const anchorLogical = pointerLogical ?? (logicalRange.from + logicalRange.to) / 2;
          const factor = Math.exp(Math.max(-100, Math.min(100, event.deltaY)) * 0.001);
          timeScale.setVisibleLogicalRange({
            from: anchorLogical + (logicalRange.from - anchorLogical) * factor,
            to: anchorLogical + (logicalRange.to - anchorLogical) * factor,
          });
          event.preventDefault();
        }
      }
      const scale = chart.priceScale('right');
      const range = scale.getVisibleRange() ?? lastPriceRange.current;
      if (!range) return;
      const bounds = element.getBoundingClientRect();
      const pointerPrice = series.coordinateToPrice(event.clientY - bounds.top);
      const anchor = pointerPrice ?? (range.from + range.to) / 2;
      const factor = Math.exp(Math.max(-100, Math.min(100, event.deltaY)) * 0.001);
      frozeFuturePrice.current = false;
      scale.setAutoScale(false);
      scale.setVisibleRange({ from: anchor + (range.from - anchor) * factor, to: anchor + (range.to - anchor) * factor });
    };
    element.addEventListener('pointerdown', startVolumeDrag, true);
    element.addEventListener('pointermove', moveVolumeDrag, true);
    element.addEventListener('pointerup', endVolumeDrag, true);
    element.addEventListener('pointercancel', endVolumeDrag, true);
    element.addEventListener('dblclick', blockVolumeDoubleClick, true);
    const chartSurface = element.parentElement;
    chartSurface?.addEventListener('wheel', zoomPriceWithWheel, { passive: false });
    // Only times: no prices or OHLC are manufactured for future navigation.
    const future = chart.addSeries(LineSeries, { visible: false, priceScaleId: 'future-time', lastValueVisible: false, priceLineVisible: false, autoscaleInfoProvider: () => null });
    futureSeriesRef.current = future;
    extendFuture.current = (to = 0) => {
      const candles = dataForDrawings.current;
      if (!candles.length) return;
      const last = candles[candles.length - 1].time;
      const step = BUCKETS[resolutionRef.current][0];
      // Bound allocation while allowing the time scale itself to keep scrolling.
      const needed = last + Math.min(100000, Math.max(512, Math.ceil(to - (candles.length - 1)) + 256)) * step;
      if (needed <= futureEnd.current) return;
      futureEnd.current = needed;
      const count = Math.ceil((needed - last) / step);
      future.setData(Array.from({ length: count }, (_, index) => ({ time: (last + (index + 1) * step) as UTCTimestamp })));
    };
    chartRef.current = chart;
    seriesRef.current = series;
    let altPressed = false;
    const setAltPressed = (pressed: boolean) => {
      if (pressed === altPressed) return;
      altPressed = pressed;
      chart.applyOptions({ crosshair: { mode: pressed ? CrosshairMode.Magnet : CrosshairMode.Normal } });
    };
    const onKeyDown = (event: KeyboardEvent) => { if (event.key === 'Alt') setAltPressed(true); };
    const onKeyUp = (event: KeyboardEvent) => { if (event.key === 'Alt') setAltPressed(false); };
    const onPointerMove = (event: PointerEvent) => setAltPressed(event.altKey);
    const onBlur = () => setAltPressed(false);
    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('keyup', onKeyUp);
    window.addEventListener('blur', onBlur);
    element.addEventListener('pointermove', onPointerMove);
    const onRange = () => {
      const range = chart.timeScale().getVisibleLogicalRange();
      if (range && range.from < 250) onOlderRef.current();
      if (range) {
        extendFuture.current(range.to);
        const scale = chart.priceScale('right');
        if (range.from > dataForDrawings.current.length - 1 && lastPriceRange.current) {
          if (scale.options().autoScale) { frozeFuturePrice.current = true; scale.setAutoScale(false); scale.setVisibleRange(lastPriceRange.current); }
        } else if (frozeFuturePrice.current) { frozeFuturePrice.current = false; scale.setAutoScale(true); }
      }
    };
    chart.timeScale().subscribeVisibleLogicalRangeChange(onRange);
    let frame: number;
    let previousProjection = '';
    let previousPoints = '';
    const project = () => {
      const candles = dataForDrawings.current;
      const next: Projection[] = [];
      if (candles.length > 1) {
        const { width, height } = chart.paneSize();
        for (const item of drawingsRef.current) {
          const x1 = timeCoordinate(chart.timeScale(), candles, item.first.time), x2 = timeCoordinate(chart.timeScale(), candles, item.second.time);
          const y1 = series.priceToCoordinate(item.first.price), y2 = series.priceToCoordinate(item.second.price);
          if (x1 === null || x2 === null || y1 === null || y2 === null) continue;
          const points = isPolyline(item.tool) ? item.points?.map(anchor => { const x = timeCoordinate(chart.timeScale(), candles, anchor.time), y = series.priceToCoordinate(anchor.price); return x === null || y === null ? null : { x, y }; }) : undefined;
          next.push({ id: item.id, tool: item.tool, x1, y1, x2, y2, width, height, change: item.first.price ? (item.second.price / item.first.price - 1) * 100 : null, points });
        }
      }
      const serialized = JSON.stringify(next);
      if (serialized !== previousProjection) { previousProjection = serialized; setProjected(next); }
      const pane = chart.paneSize();
      const priceRange = chart.priceScale('right').getVisibleRange();
      const timeRange = chart.timeScale().getVisibleRange();
      if (priceRange) {
        lastPriceRange.current = priceRange;
        if (previous.current.length) rememberCanvasRef.current(chartResolution.current, timeRange, priceRange, chart.timeScale().getVisibleLogicalRange());
      }
      const points = pointsRef.current.flatMap(point => {
        const preview = anchorPreview.current?.id === point.id ? anchorPreview.current.point : null;
        const linkedDrawing = point.polylineId ? (movingRef.current?.id === point.polylineId ? movingRef.current : drawingsRef.current.find(item => item.id === point.polylineId)) : null;
        const vertex = point.polylineIndex === undefined ? undefined : linkedDrawing?.points?.[point.polylineIndex];
        if (point.polylineId && !vertex) return [];
        const pointTime = vertex?.time ?? preview?.time ?? point.time, pointPrice = vertex?.price ?? preview?.price ?? point.price;
        const placement = preview?.placement ?? point.placement;
        const edgePrice = vertex ? pointPrice : preview?.kind === 'historical' ? preview.candleEdge : point.kind === 'historical' ? point.candleEdge : pointPrice;
        const x = timeCoordinate(chart.timeScale(), candles, pointTime, point.kind === 'projection' ? BUCKETS[resolutionRef.current][0] : undefined), y = series.priceToCoordinate(pointPrice);
        const edge = series.priceToCoordinate(edgePrice);
        if (x === null || y === null || edge === null || x < 0 || x >= pane.width || y < 0 || y >= pane.height) return [];
        const gap = Math.max(5, (placement === 'above' ? y - edge : edge - y) + 5);
        const box = pointBoxes.current.get(point.id);
        const width = box?.offsetWidth ?? 0, height = box?.offsetHeight ?? 0;
        const margin = 10;
        const left = Math.max(margin, Math.min(x - width / 2, pane.width - margin - width)) - x;
        const desiredTop = placement === 'above' ? y - gap - height : y + gap;
        const top = Math.max(margin, Math.min(desiredTop, pane.height - margin - height)) - y;
        return [{ id: point.id, x, y, left, top, width, height }];
      });
      const serializedPoints = JSON.stringify(points);
      if (serializedPoints !== previousPoints) { previousPoints = serializedPoints; setProjectedPoints(points); }
      frame = window.requestAnimationFrame(project);
    };
    frame = window.requestAnimationFrame(project);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('keyup', onKeyUp);
      window.removeEventListener('blur', onBlur);
      element.removeEventListener('pointermove', onPointerMove);
      element.removeEventListener('pointerdown', startVolumeDrag, true);
      element.removeEventListener('pointermove', moveVolumeDrag, true);
      element.removeEventListener('pointerup', endVolumeDrag, true);
      element.removeEventListener('pointercancel', endVolumeDrag, true);
      element.removeEventListener('dblclick', blockVolumeDoubleClick, true);
      endHorizontalScale();
      element.removeEventListener('pointerdown', startHorizontalScale, true);
      element.removeEventListener('pointermove', moveHorizontalScale, true);
      element.removeEventListener('pointerup', finishHorizontalScale, true);
      element.removeEventListener('pointercancel', finishHorizontalScale, true);
      window.removeEventListener('keyup', cancelHorizontalScaleOnKey);
      window.removeEventListener('blur', endHorizontalScale);
      chartSurface?.removeEventListener('wheel', zoomPriceWithWheel);
      window.cancelAnimationFrame(frame);
      chart.timeScale().unsubscribeVisibleLogicalRangeChange(onRange);
      chart.remove();
      chartRef.current = null;
      seriesRef.current = null;
      futureSeriesRef.current = null;
      volumeSeriesRef.current = null;
      futureEnd.current = 0;
      lastPriceRange.current = null;
      frozeFuturePrice.current = false;
      previous.current = { resolution: '', first: 0, length: 0 };
    };
  }, []);

  useEffect(() => {
    chartRef.current?.applyOptions({
      localization: { timeFormatter: (time: Time) => typeof time === 'number' ? new Intl.DateTimeFormat('pt-BR', { timeZone, dateStyle: 'short', timeStyle: 'short' }).format(new Date(time * 1000)) : String(time) },
      timeScale: { tickMarkFormatter: (time: Time, type: TickMarkType) => {
        if (typeof time !== 'number') return null;
        const options: Intl.DateTimeFormatOptions = type === TickMarkType.Year ? { year: 'numeric' } : type === TickMarkType.Month ? { month: 'short' } : type === TickMarkType.DayOfMonth ? { day: '2-digit', month: '2-digit' } : { hour: '2-digit', minute: '2-digit', ...(type === TickMarkType.TimeWithSeconds ? { second: '2-digit' } : {}) };
        return new Intl.DateTimeFormat('pt-BR', { timeZone, ...options }).format(new Date(time * 1000));
      } },
    });
  }, [timeZone]);

  useEffect(() => {
    const chart = chartRef.current;
    const series = seriesRef.current;
    if (!chart || !series || !data.length || !canvasViewsReady || !canvasViewsHydrated.current) return;
    const old = previous.current;
    // A resolution update renders once with the previous resolution's data.
    // Leave the saved view and previous snapshot untouched until its new data arrives.
    if (old.resolution && old.resolution !== resolution && old.data === data) return;
    const range = chart.timeScale().getVisibleLogicalRange();
    const currentTimeRange = chart.timeScale().getVisibleRange();
    const priceScale = chart.priceScale('right');
    const currentPriceRange = priceScale.getVisibleRange();
    if (old.length && old.resolution !== resolution) rememberCanvasRef.current(chartResolution.current, currentTimeRange, currentPriceRange, range);
    const savedView = canvasViews.current.get(resolution);
    const isPrepend = old.resolution === resolution && data[0].time !== old.first && data.length > old.length;
    const last = data[data.length - 1];
    const incremental = old.resolution === resolution && old.length > 1 && data[0] === old.firstItem && (
      (data.length === old.length && data[data.length - 2] === old.penultimateItem && last.time === old.lastItem?.time) ||
      (data.length === old.length + 1 && !!old.lastItem && data[data.length - 2] === old.lastItem && last.time > old.lastItem.time)
    );
    previous.current = { resolution, first: data[0].time, length: data.length, data, firstItem: data[0], lastItem: last, penultimateItem: data[data.length - 2] };
    if (old.resolution !== resolution || !old.length) {
      futureEnd.current = 0;
      futureSeriesRef.current?.setData([]);
      if (frozeFuturePrice.current) priceScale.setAutoScale(true);
      frozeFuturePrice.current = false;
    }
    if (incremental) series.update(last);
    else series.setData(data);
    volumeSeriesRef.current?.setData(data.flatMap(candle => Number.isFinite(candle.volume) && candle.volume! >= 0
      ? [{ time: candle.time, value: candle.volume!, color: candle.close >= candle.open ? '#26a69a88' : '#ef535088' }]
      : []));
    // Rebuild the time-only suffix as real bars arrive; keep indices aligned.
    if (!incremental || old.lastItem?.time !== last.time) {
      futureEnd.current = 0;
    }
    if (isPrepend && range) {
      const added = data.length - old.length;
      chart.timeScale().setVisibleLogicalRange({ from: range.from + added, to: range.to + added });
    } else if (old.resolution !== resolution || !old.length) {
      chartResolution.current = resolution;
      if (savedView) {
        chart.timeScale().setVisibleRange(savedView.time as { from: UTCTimestamp; to: UTCTimestamp });
        const anchorIndex = savedView.logical ? data.findIndex(candle => candle.time === savedView.logical!.anchor) : -1;
        if (savedView.logical && anchorIndex >= 0) chart.timeScale().setVisibleLogicalRange({ from: anchorIndex + savedView.logical.from, to: anchorIndex + savedView.logical.to });
        priceScale.setAutoScale(false);
        priceScale.setVisibleRange(savedView.price);
        lastPriceRange.current = savedView.price;
      } else {
        priceScale.setAutoScale(true);
        chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, data.length - 100), to: data.length + 5 });
      }
    }
    if (!incremental || old.lastItem?.time !== last.time) extendFuture.current(chart.timeScale().getVisibleLogicalRange()?.to ?? range?.to);
  }, [data, resolution, canvasViewsReady]);

  const toAnchor = (event: React.PointerEvent<SVGSVGElement>): Anchor | null => {
    const chart = chartRef.current, series = seriesRef.current, svg = svgRef.current;
    if (!chart || !series || !svg) return null;
    const bounds = svg.getBoundingClientRect(), pane = chart.paneSize();
    const x = Math.max(0, Math.min(pane.width - 0.001, event.clientX - bounds.left));
    const y = Math.max(0, Math.min(pane.height - 0.001, event.clientY - bounds.top));
    const logical = chart.timeScale().coordinateToLogical(x), price = series.coordinateToPrice(y), candles = dataForDrawings.current;
    if (logical === null || price === null || price <= 0 || candles.length < 2) return null;
    const left = Math.max(0, Math.min(Math.floor(logical), candles.length - 2));
    const time = Math.round(candles[left].time + (logical - left) * (candles[left + 1].time - candles[left].time));
    return Number.isFinite(time) && Number.isFinite(price) ? { time, price } : null;
  };
  const placeOptionPoint = (event: React.PointerEvent<SVGRectElement>) => {
    if (event.button !== 0 || !chartRef.current || !seriesRef.current || !svgRef.current) return;
    const bounds = svgRef.current.getBoundingClientRect();
    const x = event.clientX - bounds.left, y = event.clientY - bounds.top;
    const logical = chartRef.current.timeScale().coordinateToLogical(x);
    const candles = dataForDrawings.current;
    if (logical === null || !Number.isFinite(logical) || !candles.length) return;
    const index = Math.max(0, Math.min(candles.length - 1, Math.round(logical)));
    event.preventDefault(); event.stopPropagation();
    const candle = candles[index];
    const convertedPrice = seriesRef.current.coordinateToPrice(y);
    const scale = chartRef.current.timeScale();
    const here = scale.logicalToCoordinate(logical), before = scale.logicalToCoordinate((logical - 1) as import('lightweight-charts').Logical);
    const fraction = here !== null && before !== null && here !== before ? logical + (x - here) / (here - before) : logical;
    const futureTime = candles[candles.length - 1].time + (fraction - (candles.length - 1)) * BUCKETS[resolution][0];
    if (fraction > candles.length - 1 && futureTime > Date.now() / 1000) {
      if (convertedPrice === null || !Number.isFinite(convertedPrice) || convertedPrice <= 0) return;
      setSelectedHandle(null); onSelect(null);
      onOptionPoint({ kind: 'projection', time: Math.round(futureTime), price: convertedPrice, placement: y < chartRef.current.paneSize().height / 2 ? 'below' : 'above' });
      return;
    }
    if (fraction > candles.length - 0.5) return;
    const price = convertedPrice !== null && Number.isFinite(convertedPrice) && convertedPrice > 0 ? convertedPrice : (candle.high + candle.low) / 2;
    const placement = convertedPrice !== null && Number.isFinite(convertedPrice)
      ? (convertedPrice >= (candle.high + candle.low) / 2 ? 'above' : 'below')
      : (y <= chartRef.current.paneSize().height / 2 ? 'above' : 'below');
    setSelectedHandle(null); onSelect(null);
    onOptionPoint({ kind: 'historical', time: candle.time, price, placement, candleEdge: placement === 'above' ? candle.high : candle.low });
  };
  const createDrawing = (tool: DrawingTool, first: Anchor, second: Anchor): Drawing => ({ id: crypto.randomUUID(), tool, first, second, color: '#7db5ff', opacity: 100, line_width: 1, line_style: 'solid' });
  const draftForVertex = (anchor: Anchor): OptionPointDraft | null => {
    const candles = dataForDrawings.current, chart = chartRef.current, series = seriesRef.current;
    if (!candles.length || !chart || !series) return null;
    if (anchor.time > candles[candles.length - 1].time && anchor.time > Date.now() / 1000) {
      const y = series.priceToCoordinate(anchor.price);
      return { kind: 'projection', time: anchor.time, price: anchor.price, placement: y !== null && y < chart.paneSize().height / 2 ? 'below' : 'above' };
    }
    let low = 0, high = candles.length - 1;
    while (low < high) { const mid = Math.floor((low + high) / 2); if (candles[mid].time < anchor.time) low = mid + 1; else high = mid; }
    const index = low > 0 && anchor.time - candles[low - 1].time < candles[low].time - anchor.time ? low - 1 : low;
    const candle = candles[index], placement = anchor.price >= (candle.high + candle.low) / 2 ? 'above' : 'below';
    return { kind: 'historical', time: candle.time, price: anchor.price, placement, candleEdge: placement === 'above' ? candle.high : candle.low };
  };
  const syncPolylineCards = useRef<() => void>(() => {});
  syncPolylineCards.current = () => {
    for (const drawing of drawingsRef.current) {
      if (drawing.tool === 'polyline_price' && drawing.points) onMovePolylineCards?.(drawing.id, drawing.points.map(draftForVertex));
    }
  };
  useEffect(() => { if (historyAction) syncPolylineCards.current(); }, [historyAction]);
  const commit = (item: Drawing) => {
    onDrawingsChange(current => [...current, item]);
    if (item.tool === 'polyline_price' && item.points) onPolylineCards?.(item.points.flatMap((point, index) => { const draft = draftForVertex(point); return draft ? [{ ...draft, polylineId: item.id, polylineIndex: index }] : []; }), item.id);
    draft.current = null; polylineDraft.current = []; setPreview(null); completeRef.current();
  };
  finishPolyline.current = () => { const tool = toolRef.current, points = polylineDraft.current; if (isPolyline(tool) && points.length >= 2) commit({ ...createDrawing(tool, points[0], points[points.length - 1]), points }); };
  const updatePreview = (event: React.PointerEvent<SVGSVGElement>) => {
    const anchor = toAnchor(event), tool = toolRef.current;
    if (isPolyline(tool) && anchor && polylineDraft.current.length) {
      const points = [...polylineDraft.current, anchor];
      setPreview({ ...createDrawing(tool, points[0], anchor), id: 'preview', points });
      return;
    }
    if (tool && anchor && (draft.current || tool === 'horizontal')) setPreview({ id: 'preview', tool, first: draft.current ?? anchor, second: anchor, color: '#7db5ff', opacity: 100, line_width: 1, line_style: 'solid' });
  };
  const startCreate = (event: React.PointerEvent<SVGSVGElement>) => {
    if (event.button !== 0 || !toolRef.current) return;
    const anchor = toAnchor(event); if (!anchor) return;
    event.stopPropagation(); event.preventDefault(); setSelectedHandle(null); onSelect(null);
    if (isPolyline(toolRef.current)) {
      if (event.detail >= 2) {
        const points = polylineDraft.current;
        if (points.length >= 2) commit({ ...createDrawing(toolRef.current, points[0], points[points.length - 1]), points });
      } else if (polylineDraft.current.length < 1000 && (polylineDraft.current[polylineDraft.current.length - 1]?.time !== anchor.time || polylineDraft.current[polylineDraft.current.length - 1]?.price !== anchor.price)) {
        polylineDraft.current = [...polylineDraft.current, anchor];
        updatePreview(event);
      }
      return;
    }
    if (toolRef.current === 'horizontal') { commit(createDrawing('horizontal', anchor, anchor)); return; }
    if (draft.current) { commit(createDrawing(toolRef.current, draft.current, anchor)); return; }
    draft.current = anchor; createGesture.current = { pointer: event.pointerId, x: event.clientX, y: event.clientY };
    event.currentTarget.setPointerCapture(event.pointerId); updatePreview(event);
  };
  const startMove = (event: React.PointerEvent<SVGElement>, item: Drawing, handle: string) => {
    if (event.button !== 0) return;
    event.stopPropagation(); event.preventDefault();
    if (event.ctrlKey) { setSelectedHandle(null); onSelect(item.id, true); return; }
    if (toolRef.current) completeRef.current();
    draft.current = null; polylineDraft.current = []; setPreview(null);
    if (handle === 'body') { setSelectedHandle(null); onSelect(item.id); }
    else { setSelectedHandle({ id: item.id, handle }); onSelect(null); }
    gesture.current = { pointer: event.pointerId, startX: event.clientX, startY: event.clientY, original: item, handle };
    svgRef.current?.setPointerCapture(event.pointerId);
  };
  const onMove = (event: React.PointerEvent<SVGSVGElement>) => {
    const active = gesture.current;
    if (!active) { updatePreview(event); return; }
    if (event.pointerId !== active.pointer) return;
    const chart = chartRef.current, series = seriesRef.current; if (!chart || !series) return;
    const candles = dataForDrawings.current; if (candles.length < 2) return;
    const scale = chart.timeScale();
    const shift = (anchor: Anchor, dx: number, dy: number): Anchor | null => {
      const x = timeCoordinate(scale, candles, anchor.time), y = series.priceToCoordinate(anchor.price);
      if (x === null || y === null) return null;
      const nextLogical = scale.coordinateToLogical(x + dx), price = series.coordinateToPrice(y + dy);
      if (nextLogical === null || price === null || price <= 0) return null;
      const index = Math.max(0, Math.min(Math.floor(nextLogical), candles.length - 2));
      const time = Math.round(candles[index].time + (nextLogical - index) * (candles[index + 1].time - candles[index].time));
      return Number.isFinite(time) && Number.isFinite(price) ? { time, price } : null;
    };
    const dx = event.clientX - active.startX, dy = event.clientY - active.startY, original = active.original;
    if (isPolyline(original.tool) && original.points) {
      const index = active.handle.startsWith('point-') ? Number(active.handle.slice(6)) : -1;
      const points = original.points.map((point, i) => active.handle === 'body' || i === index ? shift(point, dx, dy) ?? point : point);
      movingRef.current = { ...original, points, first: points[0], second: points[points.length - 1] };
      setMoving(movingRef.current);
      return;
    }
    let first = original.first, second = original.second;
    if (active.handle === 'body') { first = shift(first, original.tool === 'horizontal' ? 0 : dx, dy) ?? first; second = shift(second, original.tool === 'horizontal' ? 0 : dx, dy) ?? second; }
    else if (active.handle === 'first') first = shift(first, dx, dy) ?? first;
    else if (active.handle === 'second') second = shift(second, dx, dy) ?? second;
    else { const a = shift(first, dx, dy), b = shift(second, dx, dy); if (a && b) { if (active.handle === 'top-right') { first = { ...first, price: a.price }; second = { ...second, time: b.time }; } else { first = { ...first, time: a.time }; second = { ...second, price: b.price }; } } }
    movingRef.current = { ...original, first, second };
    setMoving(movingRef.current);
  };
  const onUp = (event: React.PointerEvent<SVGSVGElement>) => {
    if (gesture.current?.pointer === event.pointerId) { const item = movingRef.current; gesture.current = null; movingRef.current = null; setMoving(null); if (item) { onDrawingsChange(current => current.map(d => d.id === item.id ? { ...d, first: item.first, second: item.second, ...(isPolyline(item.tool) ? { points: item.points } : {}) } : d)); if (item.tool === 'polyline_price' && item.points) onMovePolylineCards?.(item.id, item.points.map(draftForVertex)); } }
    const created = createGesture.current;
    if (created?.pointer === event.pointerId) { createGesture.current = null; const anchor = toAnchor(event); const tool = toolRef.current; if (anchor && draft.current && tool && (tool === 'rectangle' || tool === 'fibonacci') && Math.hypot(event.clientX - created.x, event.clientY - created.y) > 4) commit(createDrawing(tool, draft.current, anchor)); }
  };
  const projections = [...projected];
  const temporary = moving ?? preview;
  if (temporary && chartRef.current && seriesRef.current && data.length > 1) {
    const scale = chartRef.current.timeScale();
    const x = (time: number) => timeCoordinate(scale, data, time);
    const x1 = x(temporary.first.time), x2 = x(temporary.second.time), y1 = seriesRef.current.priceToCoordinate(temporary.first.price), y2 = seriesRef.current.priceToCoordinate(temporary.second.price);
    if (x1 !== null && x2 !== null && y1 !== null && y2 !== null) { const pane = chartRef.current.paneSize(); const points = isPolyline(temporary.tool) ? temporary.points?.map(anchor => { const px = x(anchor.time), py = seriesRef.current!.priceToCoordinate(anchor.price); return px === null || py === null ? null : { x: px, y: py }; }) : undefined; const p = { id: temporary.id, tool: temporary.tool, x1, y1, x2, y2, width: pane.width, height: pane.height, change: (temporary.second.price / temporary.first.price - 1) * 100, points }; const index = projections.findIndex(item => item.id === temporary.id); if (index < 0) projections.push(p); else projections[index] = p; }
  }
  const pane = chartRef.current?.paneSize();
  const selectPoint = (id: string) => {
    setPointOrder(current => {
      const next = Object.fromEntries(Object.entries(current).filter(([item]) => optionPoints.some(point => point.id === item)));
      next[id] = Object.values(current).reduce((highest, value) => Math.max(highest, value), 0) + 1;
      return next;
    });
    onSelect(id);
  };
  const startPointBoxDrag = (event: React.PointerEvent<HTMLDivElement>, id: string) => {
    if (event.button !== 0) return;
    event.preventDefault();
    event.stopPropagation();
    if (toolRef.current) completeRef.current();
    setSelectedAnchorId(null);
    selectPoint(id);
    const offset = pointBoxOffsetsRef.current[id] ?? optionPoints.find(point => point.id === id)?.boxOffset ?? { x: 0, y: 0 };
    pointBoxDrag.current = { id, pointer: event.pointerId, x: event.clientX, y: event.clientY, offsetX: offset.x, offsetY: offset.y };
    event.currentTarget.setPointerCapture(event.pointerId);
  };
  const movePointBox = (event: React.PointerEvent<HTMLDivElement>) => {
    const active = pointBoxDrag.current;
    if (!active || active.id !== event.currentTarget.dataset.pointId || active.pointer !== event.pointerId) return;
    event.preventDefault();
    const position = projectedPoints.find(item => item.id === active.id);
    if (!position) return;
    const paneWidth = pane?.width ?? Number.POSITIVE_INFINITY;
    const paneHeight = pane?.height ?? Number.POSITIVE_INFINITY;
    const minX = -position.x - position.left;
    const maxX = paneWidth - position.width - position.x - position.left;
    const minY = -position.y - position.top;
    const maxY = paneHeight - position.height - position.y - position.top;
    const x = Math.max(minX, Math.min(maxX, active.offsetX + event.clientX - active.x));
    const y = Math.max(minY, Math.min(maxY, active.offsetY + event.clientY - active.y));
    setBoxOffset(active.id, { x, y });
  };
  const endPointBoxDrag = (event: React.PointerEvent<HTMLDivElement>, cancelled = false) => {
    const active = pointBoxDrag.current;
    if (!active || active.pointer !== event.pointerId) return;
    pointBoxDrag.current = null;
    const offset = pointBoxOffsetsRef.current[active.id];
    if (cancelled) setBoxOffset(active.id, { x: active.offsetX, y: active.offsetY });
    else if (offset && (offset.x !== active.offsetX || offset.y !== active.offsetY)) onMoveOptionBox?.(active.id, offset);
    if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId);
  };
  const anchorAtPointer = (event: React.PointerEvent<HTMLSpanElement>, point: OptionPoint): OptionPointDraft | null => {
    const chart = chartRef.current, series = seriesRef.current, svg = svgRef.current;
    const candles = dataForDrawings.current;
    if (!chart || !series || !svg || !candles.length) return null;
    const bounds = svg.getBoundingClientRect(), pane = chart.paneSize();
    const x = Math.max(0, Math.min(pane.width - 0.001, event.clientX - bounds.left));
    const y = Math.max(0, Math.min(pane.height - 0.001, event.clientY - bounds.top));
    const logical = chart.timeScale().coordinateToLogical(x), convertedPrice = series.coordinateToPrice(y);
    if (logical === null || convertedPrice === null || !Number.isFinite(convertedPrice) || convertedPrice <= 0) return null;
    if (point.kind === 'historical') {
      const index = Math.max(0, Math.min(candles.length - 1, Math.round(logical))), candle = candles[index];
      const placement = convertedPrice >= (candle.high + candle.low) / 2 ? 'above' : 'below';
      return { kind: 'historical', time: candle.time, price: convertedPrice, placement, candleEdge: placement === 'above' ? candle.high : candle.low };
    }
    const last = candles[candles.length - 1], scale = chart.timeScale();
    const here = scale.logicalToCoordinate(logical), before = scale.logicalToCoordinate((logical - 1) as import('lightweight-charts').Logical);
    const fraction = here !== null && before !== null && here !== before ? logical + (x - here) / (here - before) : logical;
    const time = Math.round(last.time + (fraction - (candles.length - 1)) * BUCKETS[point.resolution][0]);
    if (time <= Date.now() / 1000) return null;
    return { kind: 'projection', time, price: convertedPrice, placement: y < pane.height / 2 ? 'below' : 'above' };
  };
  const positionForOptionAnchor = (point: OptionPoint, anchor: OptionPointDraft) => {
    const chart = chartRef.current, series = seriesRef.current;
    const candles = dataForDrawings.current;
    if (!chart || !series || !candles.length) return null;
    const pane = chart.paneSize();
    const x = timeCoordinate(chart.timeScale(), candles, anchor.time, point.kind === 'projection' ? BUCKETS[point.resolution][0] : undefined);
    const y = series.priceToCoordinate(anchor.price);
    const edgePrice = anchor.kind === 'historical' ? anchor.candleEdge : anchor.price;
    const edge = series.priceToCoordinate(edgePrice);
    if (x === null || y === null || edge === null) return null;
    const box = pointBoxes.current.get(point.id);
    const width = box?.offsetWidth ?? 0, height = box?.offsetHeight ?? 0;
    const margin = 10;
    const left = Math.max(margin, Math.min(x - width / 2, pane.width - margin - width)) - x;
    const gap = Math.max(5, (anchor.placement === 'above' ? y - edge : edge - y) + 5);
    const desiredTop = anchor.placement === 'above' ? y - gap - height : y + gap;
    const top = Math.max(margin, Math.min(desiredTop, pane.height - margin - height)) - y;
    return { x, y, left, top };
  };
  const startAnchorDrag = (event: React.PointerEvent<HTMLSpanElement>, point: OptionPoint) => {
    if (event.button !== 0) return;
    event.preventDefault(); event.stopPropagation();
    if (toolRef.current) completeRef.current();
    onSelect(null);
    setSelectedAnchorId(point.id);
    const position = projectedPoints.find(item => item.id === point.id) ?? positionForOptionAnchor(point, point);
    const offset = pointBoxOffsetsRef.current[point.id] ?? point.boxOffset ?? { x: 0, y: 0 };
    anchorDrag.current = { id: point.id, pointer: event.pointerId, x: event.clientX, y: event.clientY,
      boxLeft: position ? position.x + position.left + offset.x : 0,
      boxTop: position ? position.y + position.top + offset.y : 0,
      offsetX: offset.x, offsetY: offset.y, moved: false };
    event.currentTarget.setPointerCapture(event.pointerId);
  };
  const moveAnchor = (event: React.PointerEvent<HTMLSpanElement>) => {
    const active = anchorDrag.current;
    if (!active || active.pointer !== event.pointerId) return;
    if (!active.moved && Math.hypot(event.clientX - active.x, event.clientY - active.y) < 3) return;
    active.moved = true;
    event.preventDefault(); event.stopPropagation();
    const point = optionPoints.find(item => item.id === active.id);
    if (!point) return;
    const next = anchorAtPointer(event, point);
    if (next) {
      anchorPreview.current = { id: point.id, point: next };
      const position = positionForOptionAnchor(point, next);
      if (position) setBoxOffset(point.id, {
        x: active.boxLeft - position.x - position.left,
        y: active.boxTop - position.y - position.top,
      });
    }
  };
  const endAnchorDrag = (event: React.PointerEvent<HTMLSpanElement>, cancelled = false) => {
    const active = anchorDrag.current;
    if (!active || active.pointer !== event.pointerId) return;
    event.preventDefault(); event.stopPropagation();
    const point = optionPoints.find(item => item.id === active.id);
    const next = !cancelled && active.moved && point ? anchorAtPointer(event, point) : null;
    anchorDrag.current = null;
    anchorPreview.current = null;
    if (cancelled) setBoxOffset(active.id, { x: active.offsetX, y: active.offsetY });
    else if (next && point) {
      const position = positionForOptionAnchor(point, next);
      if (position) { const offset = {
        x: active.boxLeft - position.x - position.left,
        y: active.boxTop - position.y - position.top,
      }; setBoxOffset(point.id, offset); onMoveOptionBox?.(point.id, offset); }
    }
    if (next && point && next.kind === point.kind
      && (next.time !== point.time || next.price !== point.price || next.placement !== point.placement
        || next.kind === 'historical' && point.kind === 'historical' && next.candleEdge !== point.candleEdge)) onMoveOptionPoint(point.id, next);
    if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId);
  };
  const connectorPath = (position: (typeof projectedPoints)[number], offset: { x: number; y: number } | undefined) => {
    if (!offset || (offset.x === 0 && offset.y === 0) || position.width <= 0 || position.height <= 0) return null;
    const boxLeft = position.x + position.left + offset.x, boxTop = position.y + position.top + offset.y;
    const centerX = boxLeft + position.width / 2, centerY = boxTop + position.height / 2;
    const dx = position.x - centerX, dy = position.y - centerY;
    const scale = 1 / Math.max(Math.abs(dx) / Math.max(position.width / 2, 1), Math.abs(dy) / Math.max(position.height / 2, 1), 1);
    const endX = centerX + dx * scale, endY = centerY + dy * scale;
    const lineX = endX - position.x, lineY = endY - position.y;
    const length = Math.hypot(lineX, lineY) || 1;
    const bend = Math.min(36, Math.max(12, length * 0.12));
    const normalX = -lineY / length * bend, normalY = lineX / length * bend;
    return `M ${position.x} ${position.y} C ${position.x + lineX * 0.35 + normalX} ${position.y + lineY * 0.35 + normalY}, ${position.x + lineX * 0.65 + normalX} ${position.y + lineY * 0.65 + normalY}, ${endX} ${endY}`;
  };
  const beginPan = (event: React.PointerEvent<HTMLElement>, mode: 'space' | 'right') => {
    const chart = chartRef.current;
    if (!chart) return;
    const time = chart.timeScale().getVisibleLogicalRange();
    const price = chart.priceScale('right').getVisibleRange();
    const width = chart.paneSize().width, height = chart.paneSize().height;
    if (!time || !price || !width || !height) return;
    event.preventDefault(); event.stopPropagation();
    panGesture.current = { pointer: event.pointerId, mode, x: event.clientX, y: event.clientY, width, height, time, price };
    event.currentTarget.setPointerCapture(event.pointerId);
    setPanDragging(true);
  };
  const movePan = (event: React.PointerEvent<HTMLElement>, mode: 'space' | 'right') => {
    const active = panGesture.current, chart = chartRef.current;
    if (!active || active.mode !== mode || active.pointer !== event.pointerId || !chart) return;
    const dx = event.clientX - active.x, dy = event.clientY - active.y;
    if (dx) { const shift = dx * (active.time.to - active.time.from) / active.width; chart.timeScale().setVisibleLogicalRange({ from: active.time.from - shift, to: active.time.to - shift }); }
    if (dy) { const shift = dy * (active.price.to - active.price.from) / active.height; const scale = chart.priceScale('right'); frozeFuturePrice.current = false; scale.setAutoScale(false); scale.setVisibleRange({ from: active.price.from + shift, to: active.price.to + shift }); }
  };
  const endPan = (event: React.PointerEvent<HTMLElement>) => {
    if (panGesture.current?.pointer === event.pointerId) { panGesture.current = null; setPanDragging(false); }
  };
  return <div className="chart" aria-label="Gráfico de candles BTC perpetual"
    onPointerDown={event => { if (event.button === 2) { const tool = toolRef.current, points = polylineDraft.current; if (isPolyline(tool) && points.length) { event.preventDefault(); event.stopPropagation(); if (points.length >= 2) commit({ ...createDrawing(tool, points[0], points[points.length - 1]), points }); } else beginPan(event, 'right'); } }}
    onPointerMove={event => movePan(event, 'right')}
    onPointerUp={endPan}
    onPointerCancel={endPan}
    onContextMenu={event => event.preventDefault()}>
    <div className={`chart-inner${drawingTool || markingOptions ? ' drawing-active' : ''}`} ref={container} onPointerDown={event => { if (!drawingTool && event.button === 0) { setSelectedHandle(null); setSelectedAnchorId(null); onSelect(null); } }} />
    <div className="volume-indicator-label" aria-label="Indicador de volume em BTC">VOLUME · BTC</div>
    <svg ref={svgRef} className="drawing-layer" onPointerDown={startCreate} onPointerMove={onMove} onPointerUp={onUp} onDoubleClick={event => { const tool = toolRef.current; if (!isPolyline(tool)) return; event.preventDefault(); event.stopPropagation(); const points = polylineDraft.current; if (points.length >= 2) commit({ ...createDrawing(tool, points[0], points[points.length - 1]), points }); }} onPointerCancel={() => { gesture.current = null; createGesture.current = null; movingRef.current = null; setMoving(null); }}>
      {drawingTool && pane && <rect className="drawing-input" x="0" y="0" width={pane.width} height={pane.height} fill="transparent" />}
      {projections.map((item) => { const drawing = moving?.id === item.id ? moving : item.id === 'preview' ? preview : drawings.find(d => d.id === item.id); if (!drawing) return null;
        const dash = drawing.line_style === 'dashed' ? '6 4' : drawing.line_style === 'dotted' ? '2 3' : drawing.line_style === 'long-dashed' ? '12 5' : undefined;
        const selected = selectedDrawingIds.includes(item.id), hit = (handle = 'body') => (event: React.PointerEvent<SVGElement>) => startMove(event, drawing, handle);
        const activeHandle = selectedHandle?.id === item.id ? selectedHandle.handle : null;
        const displayColor = selected ? selectedDrawingColor(drawing.color) : drawing.color;
        const line = (x1: number, y1: number, x2: number, y2: number, key: string) => <g key={key}><line x1={x1} y1={y1} x2={x2} y2={y2} /><line className="drawing-hit" x1={x1} y1={y1} x2={x2} y2={y2} onPointerDown={hit()} /></g>;
        const alpha = (drawing.opacity ?? 100) / 100 * (item.id === 'preview' ? 0.7 : 1);
        return <g key={item.id} className={item.id === 'preview' ? 'drawing-preview' : undefined} stroke={displayColor} strokeWidth={drawing.line_width} strokeDasharray={dash} clipPath={`url(#drawing-clip-${item.id})`} strokeOpacity={alpha} fillOpacity={alpha}>
          <clipPath id={`drawing-clip-${item.id}`}><rect x="0" y="0" width={item.width} height={item.height} /></clipPath>
          {item.tool === 'trend' && line(item.x1, item.y1, item.x2, item.y2, 'trend')}
          {isPolyline(item.tool) && item.points?.map((point, index, points) => point && index > 0 && points[index - 1] ? line(points[index - 1]!.x, points[index - 1]!.y, point.x, point.y, `segment-${index}`) : null)}
          {isPolyline(item.tool) && item.points?.map((point, index) => point && <circle key={`node-${index}`} cx={point.x} cy={point.y} r="2.5" fill={displayColor} stroke="none" pointerEvents="none" />)}
          {item.tool === 'horizontal' && line(0, item.y1, item.width, item.y1, 'horizontal')}
          {item.tool === 'rectangle' && <><rect className="drawing-rect" x={Math.min(item.x1, item.x2)} y={Math.min(item.y1, item.y2)} width={Math.abs(item.x2 - item.x1)} height={Math.abs(item.y2 - item.y1)} fill={drawing.color} fillOpacity={0.12 * alpha} onPointerDown={hit()} /><text x={Math.min(item.x1, item.x2) + 4} y={Math.min(item.y1, item.y2) + 14} stroke="none">{item.change === null ? '—' : `${item.change >= 0 ? '+' : ''}${item.change.toFixed(2)}%`}</text></>}
          {item.tool === 'fibonacci' && [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1].map(level => { const y = item.y1 + (item.y2 - item.y1) * level; return <g key={level}>{line(Math.min(item.x1, item.x2), y, Math.max(item.x1, item.x2), y, String(level))}<text x={drawing.fibonacci_label_align === 'right' ? Math.max(item.x1, item.x2) - 3 : Math.min(item.x1, item.x2) + 3} y={y - 3} textAnchor={drawing.fibonacci_label_align === 'right' ? 'end' : 'start'} stroke="none">{(level * 100).toFixed(1)}%</text></g>; })}
          {(selected || activeHandle) && item.tool !== 'horizontal' && (isPolyline(item.tool) ? (item.points ?? []).flatMap((point, index) => point ? [[point.x, point.y, `point-${index}`]] : []) : [[item.x1,item.y1,'first'],[item.x2,item.y2,'second'], ...(item.tool === 'rectangle' ? [[item.x2,item.y1,'top-right'],[item.x1,item.y2,'bottom-left']] : [])]).filter(([, , handle]) => !activeHandle || activeHandle === handle).map(([x,y,handle]) => { const active = activeHandle === handle; return <circle key={String(handle)} className={`drawing-handle${active ? ' selected' : ''}`} cx={Number(x)} cy={Number(y)} r="5" style={active ? { fill: displayColor } : undefined} strokeOpacity="1" fillOpacity="1" strokeDasharray="none" onPointerDown={hit(String(handle))} />; })}
        </g>;
      })}
      {markingOptions && pane && <rect className="drawing-input option-point-input" x="0" y="0" width={pane.width} height={pane.height} fill="transparent" onPointerDown={placeOptionPoint} />}
    </svg>
    <div className="option-point-layer">
      <svg className="option-point-connectors" aria-hidden="true">
        {projectedPoints.map(position => {
          const offset = pointBoxOffsets[position.id] ?? optionPoints.find(point => point.id === position.id)?.boxOffset;
          const path = connectorPath(position, offset);
          return path ? <path key={position.id} d={path} /> : null;
        })}
      </svg>
      {projectedPoints.map(position => {
      const point = optionPoints.find(item => item.id === position.id); if (!point) return null;
      const offset = pointBoxOffsets[point.id] ?? point.boxOffset ?? { x: 0, y: 0 };
      const expiryLabel = (timestamp: number | null) => timestamp === null ? 'indisponível' : new Intl.DateTimeFormat('pt-BR', { timeZone: 'UTC', dateStyle: 'short' }).format(new Date(timestamp));
      return <div className="option-point" key={point.id} style={{ left: position.x, top: position.y, zIndex: pointOrder[point.id] ?? 0 }}>
        {!point.polylineId && <span className={`option-point-dot${selectedAnchorId === point.id ? ' selected' : ''}`} role="button" tabIndex={0} aria-label="Âncora do ponto plotado; clique e arraste para reposicionar" aria-pressed={selectedAnchorId === point.id} onPointerDown={event => startAnchorDrag(event, point)} onPointerMove={moveAnchor} onPointerUp={event => endAnchorDrag(event)} onPointerCancel={event => endAnchorDrag(event, true)} onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); setSelectedAnchorId(current => current === point.id ? null : point.id); onSelect(null); } }} />}
        <div ref={element => { if (element) pointBoxes.current.set(point.id, element); else pointBoxes.current.delete(point.id); }} data-point-id={point.id} className={`option-point-box${point.kind === 'projection' ? ' projection' : ''}${selectedId === point.id ? ' selected' : ''}`} onPointerDown={event => startPointBoxDrag(event, point.id)} onPointerMove={movePointBox} onPointerUp={event => endPointBoxDrag(event)} onPointerCancel={event => endPointBoxDrag(event, true)} style={{ left: position.left + offset.x, top: position.top + offset.y, maxWidth: Math.max(0, (pane?.width ?? 0) - 20), touchAction: 'none' }}>
          <div className="option-point-content" role="button" tabIndex={0} aria-label="Selecionar card de contratos" aria-pressed={selectedId === point.id} onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); if (toolRef.current) completeRef.current(); selectPoint(point.id); } }}>
            {point.kind === 'projection' ? <>
              <table aria-label="Estimativas dos contratos em BTC">{groupContractsByExpiry(point.contracts).map(group => <tbody key={group.timestamp ?? 'unknown'}><tr><th colSpan={3}>Venc. {expiryLabel(group.timestamp)}</th></tr>{group.contracts.map(contract => {
                const title = contract.reference ? `${contract.instrument_name} · referência ${new Intl.DateTimeFormat('pt-BR', { timeZone, dateStyle: 'short', timeStyle: 'medium' }).format(new Date(contract.reference.time * 1000))} · base forward/índice constante` : contract.reason ?? 'Calculando com referências da Deribit';
                const mark = contract.reference?.current_mark_btc;
                const trend = contract.state === 'ok' && contract.estimate_btc !== null && mark != null
                  ? contract.estimate_btc > mark ? 'up' : contract.estimate_btc < mark ? 'down' : 'flat'
                  : 'unknown';
                return <tr key={contract.instrument_name} title={title}><td>{contract.option_type === 'put' ? 'P' : 'C'}</td><td>{priceFormatter.format(contract.strike)}</td><td className={trend === 'up' ? 'option-projection-up' : trend === 'down' ? 'option-projection-down' : undefined} aria-label="Valor estimado em BTC">{trend === 'up' && <span aria-hidden="true">▲ </span>}{trend === 'down' && <span aria-hidden="true">▼ </span>}{contract.state === 'ok' && contract.estimate_btc !== null ? formatBtc(contract.estimate_btc) : contract.state === 'loading' ? '…' : '—'}</td></tr>;
              })}</tbody>)}</table>
            </> : <table aria-label="Máximas e mínimas dos contratos">{groupContractsByExpiry(point.contracts).map(group => <tbody key={group.timestamp ?? 'unknown'}><tr><th colSpan={4}>Venc. {expiryLabel(group.timestamp)}</th></tr>{group.contracts.map(contract => {
              const fallback = contract.state === 'no_data' ? 's/d' : contract.state === 'error' ? 'erro' : '…';
              const format = (value: number) => contract.quote_currency === 'BTC' ? formatBtc(value) : optionPriceFormatter.format(value);
              const high = contract.state === 'ok' && contract.high !== null ? format(contract.high) : fallback;
              const low = contract.state === 'ok' && contract.low !== null ? format(contract.low) : fallback;
              const status = contract.state === 'loading' ? 'Carregando' : contract.state === 'error' ? 'Dados indisponíveis' : contract.state === 'no_data' ? 'Sem dados históricos para este candle' : `Máxima e mínima do candle em ${contract.quote_currency}`;
              return <tr key={contract.instrument_name} title={`${contract.instrument_name} · ${status}`}><td>{contract.option_type === 'put' ? 'P' : 'C'}</td><td>{priceFormatter.format(contract.strike)}</td><td aria-label={`Máxima ${high}`}><span className="option-high" aria-hidden="true">▲</span> {high}</td><td aria-label={`Mínima ${low}`}><span className="option-low" aria-hidden="true">▼</span> {low}</td></tr>;
            })}</tbody>)}</table>}
          </div>
          {selectedId === point.id && <button type="button" className="option-point-close" aria-label="Excluir card" title="Excluir card" onPointerDown={event => event.stopPropagation()} onClick={event => { event.stopPropagation(); onDeleteOptionPoint(point.id); }}>×</button>}
        </div>
      </div>;
    })}</div>
    {(spacePan || panDragging) && pane && <div className={`pan-layer${panDragging ? ' dragging' : ''}`} style={{ width: pane.width, height: pane.height }}
      onPointerDown={event => {
        if (!spacePan || event.button !== 0 || !chartRef.current) return;
        beginPan(event, 'space');
      }}
      onPointerMove={event => movePan(event, 'space')}
      onPointerUp={endPan}
      onPointerCancel={() => { panGesture.current = null; setPanDragging(false); }} />}
  </div>;
}

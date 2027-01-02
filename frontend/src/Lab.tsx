import { useEffect, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react';
import { ColorType, createChart, CrosshairMode, LineSeries, type UTCTimestamp } from 'lightweight-charts';
import './lab.css';

const rows = [
  ['20.000', '0,0008'], ['30.000', '0,0030'], ['35.000', '0,0061'],
  ['38.000', '0,0095'], ['41.000', '0,0160'], ['46.000', '0,0393'],
];

const futureRows = [
  { type: 'P', expiry: '29/01/2027', strike: '20.000', value: '0,0008' },
  { type: 'P', expiry: '29/01/2027', strike: '30.000', value: '0,0030' },
  { type: 'P', expiry: '29/01/2027', strike: '35.000', value: '0,0061' },
  { type: 'P', expiry: '29/01/2027', strike: '38.000', value: '0,0095' },
  { type: 'P', expiry: '29/01/2027', strike: '41.000', value: '0,0160' },
  { type: 'P', expiry: '29/01/2027', strike: '46.000', value: '0,0393' },
];

export const formatLabStrike = (strike: string) => String(Number(strike.replace(/\./g, '')) / 1000);

// Separate identity and data keep Card 3 ready for its own behavior.
const experimentalRows = futureRows.map(row => ({ ...row }));
const condensedCards = [
  { id: 'future', label: 'Card 2', rows: futureRows },
  { id: 'experimental', label: 'Card 3', rows: experimentalRows },
];

const iconStates = [
  { id: 'standby', label: 'Standby', description: 'Aguardando ação' },
  { id: 'hover', label: 'Hover · próximo passo', description: 'Convite para clicar e avançar' },
  { id: 'past', label: 'Passado', description: 'Etapa passada' },
  { id: 'active', label: 'Futuro ativo', description: 'Dinâmico e monitorado' },
  { id: 'error', label: 'Erro', description: 'Erro de comunicação ou outro erro' },
  { id: 'reserved', label: 'Reservado', description: 'Estado ainda não definido' },
  { id: 'blue', label: 'Azul coringa', description: 'Uso a definir' },
  { id: 'gold', label: 'Gold · profit + alvo', description: 'Profit e alvo atingidos' },
] as const;

const darkIconStates = [
  { id: 'dark-standby', label: 'Standby', description: 'Aguardando ação' },
  { id: 'dark-hover', label: 'Hover · próximo passo', description: 'Convite para clicar e avançar' },
  { id: 'dark-past', label: 'Passado · fixo', description: 'Contrato vencido · registro histórico' },
] as const;

function IconSimulator({ title, titleId, variant = 'standard' }: { title: string; titleId: string; variant?: 'standard' | 'dark' }) {
  const [iconStateIndex, setIconStateIndex] = useState(0);
  const [iconHovered, setIconHovered] = useState(false);
  const simulatorStates = variant === 'dark'
    ? [darkIconStates[0], iconStates[3], darkIconStates[2], iconStates[4], iconStates[7]]
    : [iconStates[0], iconStates[3], iconStates[2], iconStates[4], iconStates[7]];
  const simulatorState = iconStateIndex === 0 && iconHovered
    ? variant === 'dark' ? darkIconStates[1] : iconStates[1]
    : simulatorStates[iconStateIndex];

  return <section className="lab-icon-simulator" aria-labelledby={titleId}>
    <h2 id={titleId}>{title}</h2>
    <div className="lab-icon-simulator-content">
      <button type="button" className={`lab-state-icon lab-state-${simulatorState.id}`} onMouseEnter={() => setIconHovered(true)} onMouseLeave={() => setIconHovered(false)} onClick={() => { setIconHovered(false); setIconStateIndex(index => (index + 1) % simulatorStates.length); }} aria-label={`Estado ${simulatorState.label}. Clique para ver o próximo estado.`}><svg viewBox="0 0 48 48" aria-hidden="true"><path d="M37 9H24C13 9 7 15 7 24s6 15 17 15h13v-9H25c-6 0-8-2-8-6s2-6 8-6h12z" /></svg></button>
      <div aria-live="polite"><strong>{simulatorState.label}</strong><span>{simulatorState.description}</span><small>Clique para avançar</small></div>
    </div>
  </section>;
}

export default function Lab() {
  const chartElement = useRef<HTMLDivElement>(null);
  const cardLayer = useRef<HTMLDivElement>(null);
  const cardDrag = useRef<{ id: string; pointer: number; x: number; y: number; left: number; top: number } | null>(null);
  const cardScale = useRef(1);
  const offsets = useRef<Record<string, { x: number; y: number }>>({ original: { x: 0, y: 0 }, future: { x: 0, y: 0 }, experimental: { x: 0, y: 0 } });
  const [selected, setSelected] = useState<string | null>(null);

  useEffect(() => {
    const element = chartElement.current;
    const layer = cardLayer.current;
    if (!element || !layer) return;
    const chart = createChart(element, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: '#0c1016' }, textColor: '#8e9aaa', attributionLogo: false },
      grid: { vertLines: { color: '#151d28' }, horzLines: { color: '#151d28' } },
      rightPriceScale: { borderColor: '#26303d', scaleMargins: { top: 0.1, bottom: 0.1 } },
      timeScale: { borderColor: '#26303d', timeVisible: true },
      crosshair: { mode: CrosshairMode.Normal },
      localization: { locale: 'pt-BR', priceFormatter: (price: number) => new Intl.NumberFormat('pt-BR', { maximumFractionDigits: 0 }).format(price) },
    });
    // A transparent reference provides coordinates and scales, without plotting prices.
    const reference = chart.addSeries(LineSeries, { color: 'transparent', lineVisible: false, lastValueVisible: false, priceLineVisible: false });
    const start = Math.floor(Date.now() / 3600000) * 3600 - 1000 * 3600;
    reference.setData(Array.from({ length: 2001 }, (_, index) => ({ time: (start + index * 3600) as UTCTimestamp, value: 40000 })));
    const priceScale = chart.priceScale('right');

    let frame = 0;
    let initialized = false;
    let paneWidth = 0;
    let paneHeight = 0;
    const cards = Array.from(layer.querySelectorAll<HTMLElement>('[data-lab-card]'));
    const fitCards = () => {
      const pane = chart.paneSize();
      if (!cards.length || pane.width <= 0 || pane.height <= 0) return;
      const left = Math.min(...cards.map(card => offsets.current[card.dataset.labCard!].x));
      const right = Math.max(...cards.map(card => offsets.current[card.dataset.labCard!].x + card.offsetWidth));
      const top = Math.min(...cards.map(card => offsets.current[card.dataset.labCard!].y));
      const bottom = Math.max(...cards.map(card => offsets.current[card.dataset.labCard!].y + card.offsetHeight));
      for (const card of cards) {
        const offset = offsets.current[card.dataset.labCard!];
        offset.x -= (left + right) / 2;
        offset.y -= (top + bottom) / 2;
      }
      cardScale.current = Math.min(1, Math.max(1, pane.width - 40) / (right - left), Math.max(1, pane.height - 40) / (bottom - top));
      chart.timeScale().setVisibleLogicalRange({ from: 960, to: 1040 });
      priceScale.setVisibleRange({ from: 30000, to: 50000 });
    };
    const render = () => {
      const pane = chart.paneSize();
      layer.style.width = `${pane.width}px`;
      layer.style.height = `${pane.height}px`;
      if (pane.width > 0 && pane.height > 0) {
        if (!initialized) {
          let left = 0;
          for (const card of cards) {
            offsets.current[card.dataset.labCard!] = { x: left, y: -card.offsetHeight / 2 };
            left += card.offsetWidth + 24;
          }
          initialized = true;
          fitCards();
        } else if (pane.width !== paneWidth || pane.height !== paneHeight) {
          fitCards();
        }
      }
      paneWidth = pane.width;
      paneHeight = pane.height;
      const x = chart.timeScale().logicalToCoordinate(1000 as import('lightweight-charts').Logical);
      const y = reference.priceToCoordinate(40000);
      for (const card of cards) {
        const id = card.dataset.labCard!;
        card.style.visibility = x === null || y === null ? 'hidden' : 'visible';
        if (x !== null && y !== null) { card.style.left = `${x + offsets.current[id].x * cardScale.current}px`; card.style.top = `${y + offsets.current[id].y * cardScale.current}px`; card.style.transform = `scale(${cardScale.current})`; card.style.transformOrigin = 'top left'; }
      }
      frame = window.requestAnimationFrame(render);
    };
    frame = window.requestAnimationFrame(render);

    let space = false;
    let pan: { pointer: number; x: number; y: number; width: number; height: number; time: { from: number; to: number }; price: { from: number; to: number } } | null = null;
    let alt: { pointer: number; x: number; width: number; spacing: number } | null = null;
    const down = (event: PointerEvent) => {
      if (document.body.classList.contains('target-mode-enabled') || !(event.target instanceof HTMLCanvasElement)) return;
      const bounds = element.getBoundingClientRect(), pane = chart.paneSize();
      const x = event.clientX - bounds.left, y = event.clientY - bounds.top;
      if (x < 0 || x >= pane.width || y < 0 || y >= pane.height) return;
      if (event.button === 0 && event.altKey && !event.ctrlKey && !event.metaKey && !event.shiftKey) {
        alt = { pointer: event.pointerId, x, width: pane.width, spacing: chart.timeScale().options().barSpacing };
      } else if (event.button === 2 || (event.button === 0 && space)) {
        const time = chart.timeScale().getVisibleLogicalRange(), price = priceScale.getVisibleRange();
        if (!time || !price) return;
        pan = { pointer: event.pointerId, x: event.clientX, y: event.clientY, width: pane.width, height: pane.height, time, price };
      } else return;
      event.preventDefault(); event.stopImmediatePropagation(); element.setPointerCapture(event.pointerId);
    };
    const move = (event: PointerEvent) => {
      if (alt?.pointer === event.pointerId) {
        if (!event.altKey || !(event.buttons & 1)) { alt = null; return; }
        const x = Math.max(0, Math.min(alt.width, event.clientX - element.getBoundingClientRect().left));
        const distance = alt.width - alt.x;
        if (distance > 0) chart.timeScale().applyOptions({ barSpacing: alt.spacing * Math.max(1, alt.width - x) / distance });
        event.preventDefault(); event.stopImmediatePropagation();
      } else if (pan?.pointer === event.pointerId) {
        const dx = (event.clientX - pan.x) * (pan.time.to - pan.time.from) / pan.width;
        const dy = (event.clientY - pan.y) * (pan.price.to - pan.price.from) / pan.height;
        chart.timeScale().setVisibleLogicalRange({ from: pan.time.from - dx, to: pan.time.to - dx });
        priceScale.setVisibleRange({ from: pan.price.from + dy, to: pan.price.to + dy });
        event.preventDefault(); event.stopImmediatePropagation();
      }
    };
    const end = (event: PointerEvent) => { if (pan?.pointer === event.pointerId || alt?.pointer === event.pointerId) { pan = null; alt = null; if (element.hasPointerCapture(event.pointerId)) element.releasePointerCapture(event.pointerId); event.stopImmediatePropagation(); } };
    const wheel = (event: WheelEvent) => {
      if (!event.deltaY) return;
      if (event.target instanceof Element && event.target.closest('[data-lab-card]')) {
        const time = chart.timeScale().getVisibleLogicalRange();
        const logical = chart.timeScale().coordinateToLogical(event.clientX - element.getBoundingClientRect().left);
        if (time) {
          const anchor = logical ?? (time.from + time.to) / 2;
          const factor = Math.exp(Math.max(-100, Math.min(100, event.deltaY)) * 0.001);
          chart.timeScale().setVisibleLogicalRange({ from: anchor + (time.from - anchor) * factor, to: anchor + (time.to - anchor) * factor });
          event.preventDefault();
        }
      }
      const range = priceScale.getVisibleRange();
      if (!range) return;
      const anchor = reference.coordinateToPrice(event.clientY - element.getBoundingClientRect().top) ?? (range.from + range.to) / 2;
      const factor = Math.exp(Math.max(-100, Math.min(100, event.deltaY)) * 0.001);
      priceScale.setAutoScale(false);
      priceScale.setVisibleRange({ from: anchor + (range.from - anchor) * factor, to: anchor + (range.to - anchor) * factor });
    };
    const keyDown = (event: KeyboardEvent) => {
      const editing = event.target instanceof HTMLElement && event.target.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"])');
      if (editing) return;
      if (['KeyO', 'Digit0', 'Numpad0'].includes(event.code) && event.ctrlKey && !event.altKey && !event.metaKey && !event.shiftKey) {
        fitCards();
        event.preventDefault();
      } else if (event.code === 'Space' && !(event.target instanceof HTMLElement && event.target.closest('button, a')) && !event.altKey && !event.ctrlKey && !event.metaKey) {
        space = true; event.preventDefault();
      }
    };
    const keyUp = (event: KeyboardEvent) => { if (event.code === 'Space') space = false; if (event.key === 'Alt') alt = null; };
    const blur = () => { space = false; pan = null; alt = null; };
    const context = (event: MouseEvent) => event.preventDefault();
    element.addEventListener('pointerdown', down, true); element.addEventListener('pointermove', move, true);
    element.addEventListener('pointerup', end, true); element.addEventListener('pointercancel', end, true);
    element.parentElement?.addEventListener('wheel', wheel, { passive: false }); element.addEventListener('contextmenu', context);
    window.addEventListener('keydown', keyDown); window.addEventListener('keyup', keyUp); window.addEventListener('blur', blur);
    return () => {
      window.cancelAnimationFrame(frame);
      element.removeEventListener('pointerdown', down, true); element.removeEventListener('pointermove', move, true);
      element.removeEventListener('pointerup', end, true); element.removeEventListener('pointercancel', end, true);
      element.parentElement?.removeEventListener('wheel', wheel); element.removeEventListener('contextmenu', context);
      window.removeEventListener('keydown', keyDown); window.removeEventListener('keyup', keyUp); window.removeEventListener('blur', blur);
      chart.remove();
    };
  }, []);

  const startCard = (event: ReactPointerEvent<HTMLDivElement>, id: string) => {
    if (event.button !== 0 || document.body.classList.contains('target-mode-enabled')) return;
    setSelected(id);
    const offset = offsets.current[id];
    cardDrag.current = { id, pointer: event.pointerId, x: event.clientX, y: event.clientY, left: offset.x, top: offset.y };
    event.currentTarget.setPointerCapture(event.pointerId);
  };
  const moveCard = (event: ReactPointerEvent<HTMLDivElement>) => {
    const drag = cardDrag.current;
    if (drag?.pointer === event.pointerId) offsets.current[drag.id] = { x: drag.left + (event.clientX - drag.x) / cardScale.current, y: drag.top + (event.clientY - drag.y) / cardScale.current };
  };
  const endCard = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (cardDrag.current?.pointer === event.pointerId) {
      cardDrag.current = null;
      if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId);
    }
  };
  const cardHandlers = (id: string) => ({ onPointerDown: (event: ReactPointerEvent<HTMLDivElement>) => startCard(event, id), onPointerMove: moveCard, onPointerUp: endCard, onPointerCancel: endCard });

  return <main className="lab">
    <header className="lab-header"><strong>OPTIMO</strong><span>Lab</span><span className="lab-caption">Prévia visual · dados ilustrativos</span></header>
    <div className="lab-icon-examples">
      <section className="lab-icon-legend" aria-labelledby="icon-legend-title">
        <h2 id="icon-legend-title">Legenda de estados</h2>
        <div className="lab-icon-legend-scroll"><div className="lab-icon-grid">
          {iconStates.map(state => <div className="lab-icon-example" key={state.id}>
            <span className={`lab-state-icon lab-state-${state.id === 'standby' ? 'dark-standby' : state.id === 'hover' ? 'dark-hover' : state.id === 'past' ? 'dark-past' : state.id}`} aria-hidden="true">C</span>
            <span className="lab-icon-example-label">{state.label}</span>
          </div>)}
          <div className="lab-icon-example"><span className="lab-state-icon lab-state-more" aria-hidden="true">C</span><span className="lab-icon-example-label">Outros</span></div>
        </div></div>
      </section>
      <IconSimulator title="Simulador de estados" titleId="icon-simulator-title" />
      <IconSimulator title="Simulador de estados 2" titleId="icon-simulator-2-title" variant="dark" />
    </div>
    <div className="lab-workspace">
      <aside className="lab-toolbar" aria-label="Períodos ilustrativos"><span>15m</span><span>30m</span><span>1h</span><span>2h</span><span>4h</span><span>8h</span><span>12h</span><span>1d</span><span>1w</span></aside>
      <section className="lab-chart" aria-label="Canvas de preços ilustrativo">
        <div className="lab-chart-title">BTC perpetual <span>· 1h</span></div>
        <div className="lab-chart-surface" ref={chartElement} />
        <div className="lab-card-layer" ref={cardLayer}>
        <div className={`lab-option-card${selected === 'original' ? ' selected' : ''}`} data-lab-card="original" aria-label="Card original de produção" {...cardHandlers('original')}>
          <div className="lab-card-label">Original · produção</div>
          <table><tbody><tr><th colSpan={3}>Venc. 29/01/2027</th></tr>{rows.map(([strike, value]) => <tr key={strike}><td>P</td><td>{strike}</td><td className="lab-card-up">▲ {value}</td></tr>)}</tbody></table>
        </div>
        {condensedCards.map(card => <div key={card.id} className={`lab-future-card${selected === card.id ? ' selected' : ''}`} data-lab-card={card.id} aria-label={`${card.label} de opções do Lab`} {...cardHandlers(card.id)}>
          <div className="lab-card-label">{card.label}</div>
          <table aria-label="Opções com vencimento e valor projetado"><tbody>{card.rows.map(({ type, expiry, strike, value }) => <tr key={`${type}-${expiry}-${strike}`}><td className="lab-future-type">{type}</td><td>{card.id === 'experimental' ? expiry.slice(0, 5) : expiry}</td><td>{card.id === 'experimental' ? formatLabStrike(strike) : strike}</td><td className="lab-future-up">▲ {value}</td></tr>)}</tbody></table>
        </div>)}
        </div>
      </section>
    </div>
  </main>;
}

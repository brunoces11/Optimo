import { useEffect, useRef, useState } from 'react';
import './dash.css';

type Movement = { start: string; end: string; amplitude: number; duration: number; volume_before: boolean; reflex_overlap: boolean; reflex_complete: boolean };
type Study = {
  metadata: { source: string; instrument: string; start: string; end: string; threshold: number; primary: string; internal: string };
  count: number; candidates: number;
  amplitude: { median: number | null; top: Movement[] };
  duration: { hours: number; count: number }[];
  intervals: { median: number | null; min: number | null; max: number | null; count: number; bins: { label: string; count: number }[] };
  internal: { candles: number; hours: number; daily: { date: string; count: number }[] };
  volume_reflex: { before: number; overlap: number; complete: number };
};
type CardId = 'amplitude' | 'duration' | 'intervals' | 'internal' | 'volume' | 'factors';
type Bar = { label: string; value: number; suffix?: string };
const fmt = (n: number | null, digits = 0) => n === null ? '—' : n.toLocaleString('pt-BR', { maximumFractionDigits: digits, minimumFractionDigits: digits });
const date = (value: string) => new Intl.DateTimeFormat('pt-BR', { timeZone: 'UTC', day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' }).format(new Date(value));

function Bars({ items }: { items: Bar[] }) {
  const max = Math.max(...items.map(item => item.value), 1);
  return <div className="dash-bars">{items.map(item => <div className="dash-bar-row" key={item.label}><span>{item.label}</span><div className="dash-track"><div className="dash-fill" style={{ width: `${100 * item.value / max}%` }} /></div><strong>{fmt(item.value, item.suffix === '%' ? 2 : 0)}{item.suffix ?? ''}</strong></div>)}</div>;
}

function Daily({ items }: { items: Study['internal']['daily'] }) {
  const max = Math.max(...items.map(item => item.count), 1);
  return <><div className="dash-daily" role="img" aria-label={`Destaques por dia UTC, máximo ${max} candles`}>
    {items.map(item => <div className="dash-day" key={item.date} title={`${item.date}: ${item.count} candles`}><i style={{ height: `${100 * item.count / max}%` }} /></div>)}
  </div><div className="dash-dates"><span>{items[0]?.date ?? '—'}</span><span>máximo diário: {max}</span><span>{items[items.length - 1]?.date ?? '—'}</span></div></>;
}

function Content({ id, study, detail }: { id: CardId; study: Study; detail: boolean }) {
  if (id === 'amplitude') return <><p className="dash-number">{fmt(study.amplitude.median, 2)}% <small>mediana dos movimentos</small></p><Bars items={study.amplitude.top.slice(0, detail ? 10 : 4).map(m => ({ label: `${date(m.start)} UTC${detail ? ` · ${m.duration} h` : ''}`, value: m.amplitude, suffix: '%' }))} />{detail && <p>Amplitude = máxima menos mínima, dividida pelo fechamento anterior. Ela não é o lucro de uma operação.</p>}</>;
  if (id === 'duration') return <><p className="dash-number">{study.duration[0].count + study.duration[1].count} <small>de {study.count} duraram 1 ou 2 horas</small></p><Bars items={study.duration.slice(0, detail ? 8 : 4).map(row => ({ label: `${row.hours} h`, value: row.count }))} />{detail && <p>Quantidade de representantes por duração. A seleção retrospectiva influencia essa distribuição.</p>}</>;
  if (id === 'intervals') return <><p className="dash-number">{fmt(study.intervals.median, 1)} h <small>mediana entre inícios</small></p><Bars items={study.intervals.bins.map(b => ({ label: b.label, value: b.count }))} />{detail && <p>{study.intervals.count} intervalos · mínimo {fmt(study.intervals.min)} h · máximo {fmt(study.intervals.max)} h. A mediana não prevê o próximo movimento.</p>}</>;
  if (id === 'internal') return <><p className="dash-number">{study.internal.candles} <small>candles de 15 min em {study.internal.hours} horas</small></p><Daily items={study.internal.daily} />{detail && <p>Cada barra representa um dia UTC; primeiro e último dias podem ser parciais. Vários destaques na mesma hora não são necessariamente oscilações completas.</p>}</>;
  if (id === 'volume') return <><p className="dash-number">{study.volume_reflex.before} <small>de {study.count} com pico de volume anterior</small></p><Bars items={[{ label: 'Pico anterior', value: study.volume_reflex.before }, { label: 'Reflexo sobreposto', value: study.volume_reflex.overlap }]} />{detail && <p>Pico: volume maior que 2 vezes a média das 20 horas anteriores, nas 4 horas antes do movimento. Reflexo: 4 horas após a janela; {study.volume_reflex.complete} reflexos completos. Sobreposição ocorre quando o próximo movimento começa nesse período.</p>}</>;
  return <><p className="dash-number">10× <small>alvo hipotético · +900% sobre o capital inicial</small></p><div className="dash-equations"><div>1× <span>→</span> 2× <span>→</span> 10× <small>fatores: 2 × 5</small></div><div>1× <span>→</span> 2× <span>→</span> 4× <span>→</span> 10× <small>fatores: 2 × 2 × 2,5</small></div></div>{detail && <p>Exemplos matemáticos com reinvestimento integral. Não são retornos observados: custos, perdas, execução e liquidação ainda precisam ser avaliados.</p>}</>;
}

const cards: { id: CardId; title: string; eyebrow: string; caption: string }[] = [
  { id: 'amplitude', title: 'Amplitude dos movimentos', eyebrow: 'Tamanho', caption: 'Faixa entre máxima e mínima, em %' },
  { id: 'duration', title: 'Duração das agulhadas', eyebrow: 'Tempo', caption: 'Representantes por número de horas' },
  { id: 'intervals', title: 'Intervalo entre movimentos', eyebrow: 'Recorrência', caption: 'Tempo entre inícios consecutivos' },
  { id: 'internal', title: 'Atividade dentro da hora', eyebrow: 'Detalhe de 15 min', caption: 'Candles destacados por dia UTC' },
  { id: 'volume', title: 'Volume e reflexo', eyebrow: 'Contexto', caption: 'Antes e depois da agulhada' },
  { id: 'factors', title: 'Multiplicação de capital', eyebrow: 'Cenário hipotético', caption: 'Exemplos matemáticos, não resultados' },
];

export default function Dash() {
  const [study, setStudy] = useState<Study | null>(null);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const [selected, setSelected] = useState<CardId | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const controller = new AbortController();
    setError(''); setStudy(null);
    fetch('/api/dash/pesquisa', { signal: controller.signal }).then(async response => {
      if (!response.ok) { const body = await response.json().catch(() => null); throw new Error(body?.detail || 'Não foi possível carregar a pesquisa.'); }
      return response.json() as Promise<Study>;
    }).then(value => {
      if (!value.metadata || !Array.isArray(value.amplitude?.top) || !Array.isArray(value.duration) || !Array.isArray(value.intervals?.bins) || !Array.isArray(value.internal?.daily) || !value.volume_reflex) throw new Error('Os dados recebidos estão incompletos.');
      setStudy(value);
    }).catch(reason => { if (reason.name !== 'AbortError') setError(reason instanceof Error ? reason.message : 'Não foi possível carregar a pesquisa.'); });
    return () => controller.abort();
  }, [attempt]);
  useEffect(() => { const el = dialog.current; if (!el) return; if (selected && !el.open) el.showModal(); else if (!selected && el.open) el.close(); }, [selected]);
  const current = cards.find(item => item.id === selected);
  return <main className="dash-page"><header className="dash-header"><div><p className="dash-brand">OPTIMO / PESQUISA</p><h1>Dash <span>Volatilidade BTC</span></h1><p>Movimentos destacados e contexto para investigar oportunidades no curto prazo.</p></div><a href="/">Voltar ao gráfico ↗</a></header>
    {error ? <section className="dash-state" role="alert"><h2>Pesquisa indisponível</h2><p>{error}</p><button type="button" onClick={() => setAttempt(x => x + 1)}>Tentar novamente</button></section> : !study ? <p className="dash-state" role="status">Carregando pesquisa…</p> : <>
      <div className="dash-meta"><span>{study.metadata.source} · {study.metadata.instrument}</span><span>{date(study.metadata.start)} — {date(study.metadata.end)} UTC (fim exclusivo)</span><span>{study.metadata.primary} / {study.metadata.internal} · z-score &gt; {study.metadata.threshold}</span></div>
      <div className="dash-intro"><div><h2>Uma visão dos movimentos</h2><p>{study.candidates.toLocaleString('pt-BR')} janelas candidatas · {study.count} representantes selecionados retrospectivamente, sem sobreposição.</p></div><span>Selecione um indicador para ampliar ↗</span></div>
      <div className="dash-grid">{cards.map(card => <button key={card.id} type="button" className="dash-card" onClick={() => setSelected(card.id)} aria-label={`Ampliar ${card.title}`}><div className="dash-card-head"><div><span className="dash-eyebrow">{card.eyebrow}</span><h3>{card.title}</h3><p>{card.caption}</p></div><span className="dash-expand" aria-hidden="true">↗</span></div><Content id={card.id} study={study} detail={false} /></button>)}</div>
      <p className="dash-foot">Pesquisa descritiva · amplitude não é retorno · resultados retrospectivos não são sinais antecipados.</p>
    </>}
    <dialog ref={dialog} className="dash-dialog" aria-labelledby="dash-dialog-title" onCancel={() => setSelected(null)}>{current && study && <><div className="dash-dialog-head"><div><span className="dash-eyebrow">{current.eyebrow}</span><h2 id="dash-dialog-title">{current.title}</h2><p>{current.caption}</p></div><button type="button" onClick={() => setSelected(null)} aria-label="Fechar detalhe">Fechar ✕</button></div><div className="dash-dialog-body"><Content id={current.id} study={study} detail /></div><p className="dash-dialog-foot">{study.metadata.source} · {study.metadata.instrument} · {date(study.metadata.start)} a {date(study.metadata.end)} UTC · fim exclusivo</p></>}</dialog>
  </main>;
}

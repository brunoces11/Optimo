import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import {
  backtestCatalog, backtestCurve, controlBacktest, createBacktest, deleteBacktest, listBacktests,
  type BacktestCatalog, type BacktestCurve, type BacktestParameter, type BacktestRun,
} from './api';

type Props = { onBack: () => void };
const HISTORY_WINDOW_DAYS = 183;
type FormState = {
  name: string;
  asset: 'spot' | 'options';
  referenceMarket: 'spot' | 'perpetual';
  resolution: string;
  startDate: string;
  endDate: string;
  strategyId: string;
  params: Record<string, number | boolean>;
  spotModel: 'inventory' | 'theoretical_short';
  initialQuote: number;
  initialBtc: number;
  positionSizePct: number;
  optionStructure: string;
  settlementCurrency: 'BTC' | 'USDC';
  contracts: number;
  targetDteDays: number;
  minDteDays: number;
  maxDteDays: number;
  moneynessAdjustmentPct: number;
  feeRatePct: number;
  slippageBps: number;
  riskBudgetPct: number;
  shortBorrowBpsDaily: number;
  maxMarkAgeMinutes: number;
};

const dateInputValue = (date: Date) => date.toISOString().slice(0, 10);
const yesterdayUtc = () => {
  const date = new Date();
  date.setUTCHours(0, 0, 0, 0);
  date.setUTCDate(date.getUTCDate() - 1);
  return date;
};
const initialForm = (): FormState => {
  const end = yesterdayUtc();
  const start = new Date(end);
  start.setUTCDate(start.getUTCDate() - (HISTORY_WINDOW_DAYS - 1));
  return {
    name: '', asset: 'spot', referenceMarket: 'spot', resolution: '15M', startDate: dateInputValue(start), endDate: dateInputValue(end),
    strategyId: 'support_breakout', params: {}, spotModel: 'inventory', initialQuote: 10000,
    initialBtc: 1, positionSizePct: 10, optionStructure: 'long_put', settlementCurrency: 'BTC',
    contracts: 1, targetDteDays: 30, minDteDays: 7, maxDteDays: 90,
    moneynessAdjustmentPct: 0, feeRatePct: 0, slippageBps: 0, riskBudgetPct: 5,
    shortBorrowBpsDaily: 0, maxMarkAgeMinutes: 60,
  };
};

const statusLabel: Record<BacktestRun['status'], string> = {
  queued: 'Na fila', checking: 'Verificando dados', running: 'Executando', paused: 'Pausado',
  completed: 'Concluído', cancelled: 'Cancelado', failed: 'Falhou',
};
const colors = ['#7db5ff', '#40d693', '#f4bd50', '#c08aff', '#ff8585', '#57d5d2', '#f18ad1'];
const colorFor = (id: string) => colors[[...id].reduce((hash, char) => hash + char.charCodeAt(0), 0) % colors.length];
const percent = (value: unknown) => typeof value === 'number' && Number.isFinite(value)
  ? `${value >= 0 ? '+' : ''}${value.toFixed(2)}%` : '—';
const money = (value: unknown, currency = 'USDC') => typeof value === 'number' && Number.isFinite(value)
  ? `${new Intl.NumberFormat('pt-BR', { maximumFractionDigits: 2 }).format(value)} ${currency}` : '—';
const metricCount = (counts: unknown, key: string) => {
  if (typeof counts !== 'object' || counts === null || Array.isArray(counts)) return '—';
  const value = (counts as Record<string, unknown>)[key];
  return typeof value === 'number' && Number.isFinite(value) ? String(value) : '—';
};

type BacktestPreset = {
  id: string;
  name: string;
  asset: FormState['asset'];
  strategyId?: string;
  optionStructure?: string;
};

const backtestPresets: BacktestPreset[] = [
  { id: 'spot-support-breakout', name: 'Rompimento de suporte', asset: 'spot', strategyId: 'support_breakout' },
  { id: 'spot-downtrend-ma', name: 'Tendência abaixo da média móvel', asset: 'spot', strategyId: 'downtrend_ma' },
  { id: 'spot-ma-cross', name: 'Cruzamento baixista de médias', asset: 'spot', strategyId: 'ma_cross' },
  { id: 'spot-failed-pullback', name: 'Pullback que falha em uma tendência de baixa', asset: 'spot', strategyId: 'failed_pullback' },
  { id: 'spot-bearish-momentum', name: 'Momentum baixista', asset: 'spot', strategyId: 'bearish_momentum' },
  { id: 'spot-consolidation-breakdown', name: 'Rompimento de consolidação', asset: 'spot', strategyId: 'consolidation_breakdown' },
  { id: 'option-long-put', name: 'Compra de put', asset: 'options', optionStructure: 'long_put' },
  { id: 'option-volatility-straddle', name: 'Expansão de volatilidade · straddle', asset: 'options', strategyId: 'volatility_expansion', optionStructure: 'long_straddle' },
  { id: 'option-volatility-strangle', name: 'Expansão de volatilidade · strangle', asset: 'options', strategyId: 'volatility_expansion', optionStructure: 'long_strangle' },
  { id: 'option-bear-put-spread', name: 'Bear put spread (put debit spread)', asset: 'options', optionStructure: 'bear_put_spread' },
  { id: 'option-bear-call-spread', name: 'Bear call spread (call credit spread)', asset: 'options', optionStructure: 'bear_call_spread' },
  { id: 'option-put-ratio', name: 'Put ratio spread', asset: 'options', optionStructure: 'put_ratio' },
  { id: 'option-put-backspread', name: 'Put backspread', asset: 'options', optionStructure: 'put_backspread' },
  { id: 'option-protected-risk-reversal', name: 'Risk reversal baixista com risco definido', asset: 'options', optionStructure: 'protected_risk_reversal' },
];

function PerformanceChart({ title, runs, curves, catalog }: {
  title: string; runs: BacktestRun[]; curves: Record<string, BacktestCurve>; catalog: BacktestCatalog | null;
}) {
  const selected = runs.filter(run => run.config?.asset === (title === 'Bitcoin à vista' ? 'spot' : 'options'));
  const series = selected.flatMap(run => {
    const points = curves[run.id]?.points ?? [];
    const valid = points.filter(point => point.equity_quote !== null && Number.isFinite(point.equity_quote));
    const initial = valid[0]?.equity_quote;
    if (valid.length < 2 || typeof initial !== 'number' || initial === 0) return [];
    return [{ run, points: points.map(point => ({ ...point,
      value: typeof point.equity_quote === 'number' && Number.isFinite(point.equity_quote)
        ? (point.equity_quote / initial - 1) * 100 : null,
    })) }];
  });
  const all = series.flatMap(item => item.points.map(point => point.value)
    .filter((value): value is number => value !== null));
  const min = all.length ? Math.min(0, ...all) : -1;
  const max = all.length ? Math.max(0, ...all) : 1;
  const range = Math.max(0.1, max - min);
  const y = (value: number) => 204 - ((value - min) / range) * 180;
  const zeroY = y(0);
  const makePath = (points: { time_ms: number; value: number | null }[], run: BacktestRun) => {
    const configuredStart = Number(run.config?.start_ms);
    const configuredEnd = Number(run.config?.end_ms);
    const start = Number.isFinite(configuredStart) ? configuredStart : points[0]?.time_ms ?? 0;
    const end = Number.isFinite(configuredEnd) && configuredEnd > start
      ? configuredEnd : points[points.length - 1]?.time_ms ?? start;
    const duration = Math.max(1, end - start);
    let path = '';
    let connected = false;
    for (const point of points) {
      if (point.value === null) {
        connected = false;
        continue;
      }
      const ratio = Math.max(0, Math.min(1, (point.time_ms - start) / duration));
      const x = 42 + 706 * ratio;
      path += `${connected ? 'L' : 'M'}${x.toFixed(2)} ${y(point.value).toFixed(2)} `;
      connected = true;
    }
    return path.trim();
  };
  const dateLabel = (value?: number) => value ? new Intl.DateTimeFormat('pt-BR', { timeZone: 'UTC', day: '2-digit', month: 'short', year: '2-digit' }).format(new Date(value)) : '—';
  return <section className="backtest-market" aria-label={title}>
    <div className="backtest-section-heading"><h2>{title}</h2><span>Retorno acumulado · candles fechados</span></div>
    {series.length ? <>
      <svg className="backtest-chart" viewBox="0 0 760 230" role="img" aria-label={`Curvas reais de backtest para ${title}`} preserveAspectRatio="none">
        {[24, 69, 114, 159, 204].map(value => <line key={value} x1="42" x2="748" y1={value} y2={value} className="backtest-gridline" />)}
        <line x1="42" x2="748" y1={zeroY} y2={zeroY} className="backtest-zero-line" />
        <text x="4" y="29">{max.toFixed(1)}%</text><text x="8" y={Math.min(218, zeroY + 4)}>0%</text><text x="4" y="207">{min.toFixed(1)}%</text>
        {series.map(({ run, points }) => <path key={run.id} d={makePath(points, run)} className="backtest-series" style={{ stroke: colorFor(run.id) }} />)}
      </svg>
      <div className="backtest-legend" aria-label="Estratégias no gráfico">
        {series.map(({ run }) => <span key={run.id}><i className="legend-dot" style={{ background: colorFor(run.id) }} />{run.name}</span>)}
      </div>
      <div className="backtest-chart-dates"><span>{dateLabel(series[0].points[0]?.time_ms)}</span><span>{dateLabel(series[0].points[series[0].points.length - 1]?.time_ms)}</span></div>
    </> : <div className="backtest-chart-empty">{selected.length ? 'A curva será exibida conforme o simulador registrar os resultados.' : 'Nenhum teste deste mercado foi criado ainda.'}</div>}
    {selected.length > 0 && <div className="backtest-curve-status">{selected.length} {selected.length === 1 ? 'teste' : 'testes'} · cada curva usa os resultados persistidos da execução</div>}
    <span className="visually-hidden">{catalog?.execution.zero_volume}</span>
  </section>;
}

function ParameterField({ field, value, onChange }: {
  field: BacktestParameter; value: number | boolean; onChange: (value: number | boolean) => void;
}) {
  if (field.type === 'boolean') return <label className="backtest-check-field">
    <input type="checkbox" checked={Boolean(value)} onChange={event => onChange(event.target.checked)} />
    <span><strong>{field.label}</strong><small>{field.help}</small></span>
  </label>;
  return <label className="backtest-field">
    <span>{field.label}</span>
    <input type="number" min={field.min} max={field.max} step={field.step} value={Number(value)}
      onChange={event => onChange(event.target.value === '' ? field.min : Number(event.target.value))} required />
    <small>{field.help}</small>
  </label>;
}

export default function BacktestScreen({ onBack }: Props) {
  const [catalog, setCatalog] = useState<BacktestCatalog | null>(null);
  const [runs, setRuns] = useState<BacktestRun[]>([]);
  const [curves, setCurves] = useState<Record<string, BacktestCurve>>({});
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [selectedPresetId, setSelectedPresetId] = useState('');
  const [editingRunId, setEditingRunId] = useState<string | null>(null);
  const [form, setForm] = useState<FormState>(initialForm);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [workingId, setWorkingId] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [error, setError] = useState('');
  const dialogRef = useRef<HTMLDialogElement>(null);
  const curveVersions = useRef(new Map<string, number>());
  const refreshBusy = useRef(false);
  const selectedPreset = backtestPresets.find(item => item.id === selectedPresetId) ?? null;
  const strategy = catalog?.strategies.find(item => item.id === form.strategyId);
  const activeRun = runs.find(run => run.id === selectedId) ?? null;
  const runningCount = runs.filter(run => ['checking', 'running', 'queued'].includes(run.status)).length;

  useEffect(() => {
    const controller = new AbortController();
    let active = true;
    void Promise.all([backtestCatalog(controller.signal), listBacktests(controller.signal)])
      .then(([nextCatalog, nextRuns]) => {
        if (!active) return;
        setCatalog(nextCatalog);
        setRuns(nextRuns);
        setSelectedId(nextRuns[0]?.id ?? null);
      })
      .catch(reason => { if (active && reason?.name !== 'AbortError') setError(reason instanceof Error ? reason.message : 'Não foi possível iniciar a tela de backtest.'); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; controller.abort(); };
  }, []);

  useEffect(() => {
    let active = true;
    const refresh = async () => {
      if (refreshBusy.current) return;
      refreshBusy.current = true;
      try {
        const nextRuns = await listBacktests();
        if (!active) return;
        setRuns(nextRuns);
        await Promise.all(nextRuns.map(async run => {
          if (curveVersions.current.get(run.id) === run.updated_ms) return;
          try {
            const curve = await backtestCurve(run.id);
            if (!active) return;
            setCurves(current => ({ ...current, [run.id]: curve }));
            curveVersions.current.set(run.id, run.updated_ms);
          } catch { /* A curva permanece no último estado conhecido e será tentada no próximo ciclo. */ }
        }));
        if (active) setError('');
      } catch (reason) {
        if (active) setError(reason instanceof Error ? reason.message : 'Falha ao atualizar os backtests.');
      } finally { refreshBusy.current = false; }
    };
    const timer = window.setInterval(() => { void refresh(); }, 2500);
    return () => { active = false; window.clearInterval(timer); };
  }, []);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    if (dialogOpen && !dialog.open) dialog.showModal();
    if (!dialogOpen && dialog.open) dialog.close();
  }, [dialogOpen]);

  const grouped = useMemo(() => ({
    spot: runs.filter(run => run.config?.asset === 'spot'),
    options: runs.filter(run => run.config?.asset === 'options'),
  }), [runs]);

  const openNew = () => {
    setForm(initialForm());
    setSelectedPresetId('');
    setEditingRunId(null);
    setError('');
    setDialogOpen(true);
  };

  const choosePreset = (presetId: string) => {
    setSelectedPresetId(presetId);
    setError('');
    const preset = backtestPresets.find(item => item.id === presetId);
    if (!preset || !catalog) return;
    const base = initialForm();
    const strategyId = preset.strategyId ?? 'support_breakout';
    const selectedStrategy = catalog.strategies.find(item => item.id === strategyId);
    setForm({
      ...base,
      name: `${preset.name} · ${preset.asset === 'spot' ? 'BTC spot' : 'Opções'}`,
      asset: preset.asset,
      referenceMarket: preset.asset === 'options' ? 'perpetual' : 'spot',
      strategyId,
      params: Object.fromEntries((selectedStrategy?.params ?? []).map(field => [field.key, field.default])),
      optionStructure: preset.optionStructure ?? base.optionStructure,
    });
  };

  const openEdit = (run: BacktestRun) => {
    if (!catalog || !run.config) {
      setError('Não foi possível carregar a configuração desse backtest.');
      return;
    }
    const config = run.config;
    const asset = config.asset === 'options' ? 'options' : 'spot';
    const strategyId = typeof config.strategy_id === 'string' ? config.strategy_id : '';
    const optionStructure = typeof config.option_structure === 'string' ? config.option_structure : '';
    const preset = backtestPresets.find(item => item.asset === asset && (asset === 'spot'
      ? item.strategyId === strategyId : item.optionStructure === optionStructure));
    const selectedStrategy = catalog.strategies.find(item => item.id === strategyId);
    if (!preset || !selectedStrategy) {
      setError('Esse backtest usa uma estratégia que não está disponível no catálogo atual.');
      return;
    }
    const base = initialForm();
    const numberValue = (key: string, fallback: number) => {
      const value = config[key];
      return typeof value === 'number' && Number.isFinite(value) ? value : fallback;
    };
    const dateValue = (key: string, offset: number, fallback: string) => {
      const value = numberValue(key, Number.NaN);
      return Number.isFinite(value) ? dateInputValue(new Date(value - offset)) : fallback;
    };
    const params = typeof config.params === 'object' && config.params !== null && !Array.isArray(config.params)
      ? config.params as FormState['params'] : {};
    setForm({
      ...base,
      name: `${run.name} · reexecução`.slice(0, 120),
      asset,
      referenceMarket: config.reference_market === 'perpetual' ? 'perpetual' : 'spot',
      resolution: typeof config.resolution === 'string' ? config.resolution : base.resolution,
      startDate: dateValue('start_ms', 0, base.startDate),
      endDate: dateValue('end_ms', 86_400_000, base.endDate),
      strategyId,
      params,
      spotModel: config.spot_model === 'theoretical_short' ? 'theoretical_short' : 'inventory',
      initialQuote: numberValue('initial_quote', base.initialQuote),
      initialBtc: numberValue('initial_btc', base.initialBtc),
      positionSizePct: numberValue('position_size_pct', base.positionSizePct),
      optionStructure: optionStructure || base.optionStructure,
      settlementCurrency: config.settlement_currency === 'USDC' ? 'USDC' : 'BTC',
      contracts: numberValue('contracts', base.contracts),
      targetDteDays: numberValue('target_dte_days', base.targetDteDays),
      minDteDays: numberValue('min_dte_days', base.minDteDays),
      maxDteDays: numberValue('max_dte_days', base.maxDteDays),
      moneynessAdjustmentPct: numberValue('moneyness_adjustment_pct', base.moneynessAdjustmentPct),
      feeRatePct: numberValue('fee_rate_pct', base.feeRatePct),
      slippageBps: numberValue('slippage_bps', base.slippageBps),
      riskBudgetPct: numberValue('risk_budget_pct', base.riskBudgetPct),
      shortBorrowBpsDaily: numberValue('short_borrow_bps_daily', base.shortBorrowBpsDaily),
      maxMarkAgeMinutes: numberValue('max_mark_age_minutes', base.maxMarkAgeMinutes),
    });
    setSelectedPresetId(preset.id);
    setEditingRunId(run.id);
    setSelectedId(run.id);
    setError('');
    setDialogOpen(true);
  };

  const setField = <K extends keyof FormState>(key: K, value: FormState[K]) => setForm(current => ({ ...current, [key]: value }));
  const changeStrategy = (id: string) => {
    const next = catalog?.strategies.find(item => item.id === id);
    setForm(current => ({ ...current, strategyId: id,
      params: next ? Object.fromEntries(next.params.map(field => [field.key, field.default])) : {},
      optionStructure: id === 'volatility_expansion' ? 'long_straddle' : current.optionStructure,
      referenceMarket: id === 'volatility_expansion' ? 'perpetual' : current.referenceMarket }));
  };

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!catalog || !strategy) return;
    const startDateMs = Date.parse(`${form.startDate}T00:00:00.000Z`);
    const endDateMs = Date.parse(`${form.endDate}T00:00:00.000Z`) + 86_400_000;
    if (!Number.isFinite(startDateMs) || !Number.isFinite(endDateMs) ||
        endDateMs - startDateMs > HISTORY_WINDOW_DAYS * 86_400_000) {
      setError(`O período selecionado pode ter no máximo ${HISTORY_WINDOW_DAYS} dias (seis meses).`);
      return;
    }
    const interval = catalog.resolutions.find(item => item.id === form.resolution);
    const stepMs = (interval?.seconds ?? 900) * 1000;
    const offsetMs = (interval?.offset_seconds ?? 0) * 1000;
    const alignUp = (value: number) => Math.ceil((value - offsetMs) / stepMs) * stepMs + offsetMs;
    const startMs = alignUp(startDateMs);
    const endMs = alignUp(endDateMs);
    if (!Number.isFinite(startMs) || !Number.isFinite(endMs) || endMs <= startMs) {
      setError('Escolha um período válido, com início antes do fim.');
      return;
    }
    setSaving(true);
    setError('');
    try {
      const config = {
        version: catalog.version, asset: form.asset, resolution: form.resolution,
        start_ms: startMs, end_ms: endMs, strategy_id: form.strategyId, params: form.params,
        reference_market: form.asset === 'options' ? form.referenceMarket : 'spot',
        spot_model: form.spotModel, initial_quote: form.initialQuote, initial_btc: form.initialBtc,
        position_size_pct: form.positionSizePct, option_structure: form.optionStructure,
        settlement_currency: form.settlementCurrency, contracts: form.contracts,
        target_dte_days: form.targetDteDays, min_dte_days: form.minDteDays,
        max_dte_days: form.maxDteDays, moneyness_adjustment_pct: form.moneynessAdjustmentPct,
        fee_rate_pct: form.feeRatePct, slippage_bps: form.slippageBps,
        risk_budget_pct: form.riskBudgetPct,
        short_borrow_bps_daily: form.shortBorrowBpsDaily,
        max_mark_age_minutes: form.maxMarkAgeMinutes,
      };
      const name = form.name.trim() || `${strategy.name} · ${form.asset === 'spot' ? 'Spot' : catalog.option_structures.find(item => item.id === form.optionStructure)?.name}`;
      const run = await createBacktest(name, config, crypto.randomUUID());
      setSelectedId(run.id);
      setRuns(current => [run, ...current.filter(item => item.id !== run.id)]);
      setEditingRunId(null);
      setDialogOpen(false);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Não foi possível criar o backtest.');
    } finally { setSaving(false); }
  };

  const control = async (run: BacktestRun, action: 'pause' | 'resume' | 'cancel') => {
    setWorkingId(run.id);
    setError('');
    try {
      const updated = await controlBacktest(run.id, action);
      setRuns(current => current.map(item => item.id === updated.id ? updated : item));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Não foi possível alterar esse backtest.');
    } finally { setWorkingId(null); }
  };

  const removeRun = async (run: BacktestRun) => {
    if (['queued', 'checking', 'running', 'paused'].includes(run.status)) {
      setError('Cancele o backtest e aguarde o status final antes de excluí-lo.');
      return;
    }
    if (!window.confirm(`Excluir “${run.name}”? O resultado e as operações desta execução serão removidos permanentemente. O cache compartilhado de mercado será preservado.`)) return;
    setDeletingId(run.id);
    setError('');
    try {
      await deleteBacktest(run.id);
      setRuns(current => current.filter(item => item.id !== run.id));
      setSelectedId(current => current === run.id ? runs.find(item => item.id !== run.id)?.id ?? null : current);
      setCurves(current => {
        const next = { ...current };
        delete next[run.id];
        return next;
      });
      curveVersions.current.delete(run.id);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Não foi possível excluir o backtest.');
    } finally { setDeletingId(null); }
  };

  const startMax = dateInputValue(yesterdayUtc());
  return <section className="backtest-screen" aria-labelledby="backtest-title">
    <div className="backtest-screen-top">
      <div><h1 id="backtest-title">Backtesting</h1></div>
      <button type="button" className="backtest-new" onClick={openNew} disabled={loading || !catalog}>+ Novo backtest</button>
    </div>
    {error && !dialogOpen && <div className="backtest-inline-error" role="alert">{error}</div>}
    <div className="backtest-layout">
      <div className="backtest-charts">
        <PerformanceChart title="Bitcoin à vista" runs={grouped.spot} curves={curves} catalog={catalog} />
        <PerformanceChart title="Opções de Bitcoin" runs={grouped.options} curves={curves} catalog={catalog} />
      </div>
      <aside className="backtest-tests" aria-label="Backtests salvos">
        <div className="backtest-tests-heading"><h2>Testes salvos</h2><span>{runs.length}</span></div>
        {loading && <div className="backtest-loading">Carregando histórico de execuções…</div>}
        {!loading && runs.length === 0 && <div className="backtest-empty-hint">Crie um teste para começar a comparar as curvas.</div>}
        <div className="backtest-test-list">
          {runs.map(run => {
            const result = run.result;
            const returnPct = result?.realized_pnl_return_pct;
            const isSelected = run.id === selectedId;
            const isActive = ['checking', 'running', 'queued', 'paused'].includes(run.status);
            return <div key={run.id} className={`backtest-test-row${isSelected ? ' selected' : ''}`}>
              <button type="button" className="backtest-test-select" aria-pressed={isSelected} onClick={() => setSelectedId(run.id)}>
                <span className="backtest-test-copy"><strong>{run.name}</strong>
                  <small className={`backtest-status ${run.status}`}>{statusLabel[run.status]}{['checking', 'running', 'queued', 'paused'].includes(run.status) ? ` · ${(run.progress * 100).toFixed(0)}%` : ''}</small>
                </span>
                <span className={`backtest-test-result${typeof returnPct === 'number' ? returnPct >= 0 ? ' up' : ' down' : ''}`} title="P&L realizado como porcentagem do capital inicial" aria-label={`P&L realizado sobre o capital inicial: ${percent(returnPct)}`}>{percent(returnPct)}</span>
              </button>
              <div className="backtest-test-actions" aria-label={`Ações de ${run.name}`}>
                <button type="button" className="backtest-icon-button" aria-label={`Editar ${run.name}`} title="Editar e executar novamente" onClick={() => openEdit(run)}>
                  <svg viewBox="0 0 16 16" aria-hidden="true"><path d="m10.9 2.1 3 3L5 14H2v-3zM9.8 3.2l3 3" /></svg>
                </button>
                <button type="button" className="backtest-icon-button danger" aria-label={`Excluir ${run.name}`} title={isActive ? 'Cancele e aguarde o fim antes de excluir' : 'Excluir backtest'} disabled={isActive || deletingId === run.id} onClick={() => void removeRun(run)}>
                  <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2.5 4h11M6 4V2.5h4V4m2.5 0-.6 10H4.1L3.5 4m2.8 2.2v5.4m3.4-5.4v5.4" /></svg>
                </button>
              </div>
            </div>;
          })}
        </div>
        {activeRun && <section className="backtest-selected" aria-label="Resumo do backtest selecionado">
          <div className="backtest-selected-title"><strong>{activeRun.name}</strong><span className={`backtest-status ${activeRun.status}`}>{statusLabel[activeRun.status]}</span></div>
          {['checking', 'running', 'queued'].includes(activeRun.status) && <div className="backtest-progress" role="progressbar" aria-valuenow={Math.round(activeRun.progress * 100)} aria-valuemin={0} aria-valuemax={100}><span style={{ width: `${Math.max(0, Math.min(100, activeRun.progress * 100))}%` }} /></div>}
          {activeRun.error && <p className="backtest-run-error">{activeRun.error}</p>}
          {activeRun.result && <dl className="backtest-metrics">
            <div><dt>Retorno total</dt><dd>{percent(activeRun.result.total_return_pct)}</dd></div>
            <div><dt>Capital inicial</dt><dd>{money(activeRun.result.initial_equity_quote)}</dd></div>
            <div><dt>Drawdown</dt><dd>{percent(typeof activeRun.result.max_drawdown_pct === 'number' ? -activeRun.result.max_drawdown_pct : null)}</dd></div>
            <div><dt>Operações fechadas</dt><dd>{String(activeRun.result.closed_trades ?? 0)}</dd></div>
            <div><dt>P&amp;L realizado</dt><dd>{money(activeRun.result.realized_pnl_quote)}</dd></div>
            <div><dt>P&amp;L realizado (%)</dt><dd>{percent(activeRun.result.realized_pnl_return_pct)}</dd></div>
            {activeRun.config?.strategy_id === 'volatility_expansion' && <>
              <div><dt>Escore multiplicativo médio</dt><dd>{typeof activeRun.result.mean_entry_factor_score === 'number' ? activeRun.result.mean_entry_factor_score.toFixed(2) : '—'}</dd></div>
              <div><dt>Entradas vetadas pelo orçamento</dt><dd>{metricCount(activeRun.result.counts, 'rejected_risk_budget')}</dd></div>
            </>}
          </dl>}
          {activeRun.result && Array.isArray(activeRun.result.warnings) && activeRun.result.warnings.length > 0 && <p className="backtest-result-note">Há lacunas de dados ou margem estimada; retorno e drawdown podem ficar indisponíveis. O gráfico mostra interrupções quando faltam marcações.</p>}
          <div className="backtest-run-controls">
            {activeRun.status === 'running' && <button type="button" disabled={workingId === activeRun.id} onClick={() => void control(activeRun, 'pause')}>Pausar</button>}
            {(activeRun.status === 'paused' || activeRun.status === 'failed') && <button type="button" disabled={workingId === activeRun.id} onClick={() => void control(activeRun, 'resume')}>{activeRun.status === 'failed' ? 'Tentar novamente' : 'Continuar'}</button>}
            {['checking', 'running', 'queued', 'paused'].includes(activeRun.status) && <button type="button" disabled={workingId === activeRun.id} onClick={() => void control(activeRun, 'cancel')}>Cancelar</button>}
          </div>
        </section>}
        {runningCount > 1 && <div className="backtest-empty-hint">Os dados base Deribit ficam em cache e são reutilizados entre execuções compatíveis.</div>}
      </aside>
    </div>
    <div className="backtest-footer"><button type="button" onClick={onBack}>Voltar ao gráfico</button></div>

    <dialog ref={dialogRef} className="backtest-config-dialog" aria-labelledby="backtest-modal-title" onCancel={() => setDialogOpen(false)} onClose={() => setDialogOpen(false)}>
      <form onSubmit={event => void submit(event)}>
        <div className="backtest-modal-head"><div><h2 id="backtest-modal-title">{editingRunId ? 'Editar backtest' : 'Novo backtest'}</h2><p>{editingRunId ? 'Ao confirmar, uma nova execução será criada com estes parâmetros. O resultado original permanece salvo para comparação.' : selectedPreset ? 'Revise os valores do preset; eles ficam registrados nesta execução.' : 'Escolha um preset para abrir seus parâmetros editáveis.'}</p></div><button type="button" aria-label="Fechar" onClick={() => setDialogOpen(false)}>×</button></div>
        {!catalog ? <p>Carregando opções de configuração…</p> : <>
          <div className="backtest-preset-picker">
            <label className="backtest-field"><span>Preset de estratégia</span>
              <select value={selectedPresetId} onChange={event => choosePreset(event.target.value)}>
                <option value="">Selecione o backtest que deseja iniciar</option>
                <optgroup label="Bitcoin à vista">
                  {backtestPresets.filter(item => item.asset === 'spot').map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
                </optgroup>
                <optgroup label="Opções de Bitcoin">
                  {backtestPresets.filter(item => item.asset === 'options').map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
                </optgroup>
              </select>
              {!selectedPreset && <small>Escolha um preset para abrir seus parâmetros editáveis.</small>}
            </label>
          </div>
          {selectedPreset && <>
          <div className="backtest-preset-selected">
            <div><strong>{selectedPreset.name}</strong><small>{selectedPreset.asset === 'spot' ? 'Backtest de Bitcoin à vista' : 'Backtest de estrutura de opções'}</small></div>
            <button type="button" onClick={() => { setSelectedPresetId(''); setError(''); }}>Trocar preset</button>
          </div>
          <div className="backtest-form-grid">
            <label className="backtest-field"><span>Nome do teste</span><input type="text" maxLength={120} value={form.name} placeholder="Ex.: Rompimento 15m · spot" onChange={event => setField('name', event.target.value)} /></label>
            <label className="backtest-field"><span>Timeframe do sinal</span><select value={form.resolution} onChange={event => setField('resolution', event.target.value)}>{catalog.resolutions.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}</select><small>O padrão é 15 minutos; o timeframe pode ser ajustado.</small></label>
            {selectedPreset.asset === 'options' && <label className="backtest-field"><span>Estratégia de entrada</span><select value={form.strategyId} onChange={event => changeStrategy(event.target.value)}>{catalog.strategies.filter(item => item.assets.includes('options')).map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select><small>Os presets iniciam com BTC-PERPETUAL; a referência pode ser alterada na seção de opções.</small></label>}
            <label className="backtest-field"><span>Data inicial (UTC)</span><input type="date" value={form.startDate} max={form.endDate || startMax} onChange={event => setField('startDate', event.target.value)} required /></label>
            <label className="backtest-field"><span>Data final (UTC, inclusiva)</span><input type="date" value={form.endDate} min={form.startDate} max={startMax} onChange={event => setField('endDate', event.target.value)} required /><small>O histórico comporta até seis meses; a data padrão termina ontem para evitar candle aberto.</small></label>
          </div>
          {strategy && <section className="backtest-param-section"><h3>{selectedPreset.asset === 'options' ? 'Parâmetros do sinal de entrada' : 'Parâmetros da estratégia'}</h3><p>{strategy.description}</p><div className="backtest-form-grid">{strategy.params.map(field => <ParameterField key={field.key} field={field} value={form.params[field.key] ?? field.default} onChange={value => setForm(current => ({ ...current, params: { ...current.params, [field.key]: value } }))} />)}</div></section>}
          <section className="backtest-param-section"><h3>{form.asset === 'spot' ? 'Capital e execução spot' : 'Estrutura e execução de opções'}</h3>
            {form.asset === 'spot' ? <div className="backtest-form-grid">
              <label className="backtest-field"><span>Modelo para sinais de venda</span><select value={form.spotModel} onChange={event => setField('spotModel', event.target.value as FormState['spotModel'])}><option value="inventory">Vender BTC que já possuo</option><option value="theoretical_short">Short teórico com saldo BTC negativo</option></select><small>O segundo modelo é comparativo e não representa spot executável.</small></label>
              <label className="backtest-field"><span>Saldo inicial (USDC)</span><input type="number" min="0" step="any" value={form.initialQuote} onChange={event => setField('initialQuote', Number(event.target.value))} required /></label>
              <label className="backtest-field"><span>Saldo inicial (BTC)</span><input type="number" min="0" step="any" value={form.initialBtc} onChange={event => setField('initialBtc', Number(event.target.value))} required /></label>
              <label className="backtest-field"><span>Capital por operação (%)</span><input type="number" min="0.1" max="100" step="0.1" value={form.positionSizePct} onChange={event => setField('positionSizePct', Number(event.target.value))} required /></label>
              {form.spotModel === 'theoretical_short' && <label className="backtest-field"><span>Custo diário do BTC vendido (bps)</span><input type="number" min="0" max="1000" step="0.1" value={form.shortBorrowBpsDaily} onChange={event => setField('shortBorrowBpsDaily', Number(event.target.value))} required /><small>Aplicado ao notional de BTC negativo; padrão 0 precisa ser ajustado.</small></label>}
              <label className="backtest-field"><span>Taxa por operação (%)</span><input type="number" min="0" max="10" step="0.001" value={form.feeRatePct} onChange={event => setField('feeRatePct', Number(event.target.value))} required /><small>Informe a taxa da sua conta; padrão 0 não inclui comissão.</small></label>
              <label className="backtest-field"><span>Slippage (bps)</span><input type="number" min="0" max="1000" step="0.1" value={form.slippageBps} onChange={event => setField('slippageBps', Number(event.target.value))} required /></label>
            </div> : <div className="backtest-form-grid">
              <div className="backtest-preset-value"><span>Estrutura do preset</span><strong>{catalog.option_structures.find(item => item.id === form.optionStructure)?.name ?? selectedPreset.name}</strong><small>As pernas são escolhidas no histórico por moneyness relativo ao sinal e mesmo vencimento. A referência selecionada fornece o preço do ativo para selecionar os strikes.</small></div>
              <label className="backtest-field"><span>Referência do sinal e dos strikes</span><select value={form.referenceMarket} onChange={event => setField('referenceMarket', event.target.value as FormState['referenceMarket'])} disabled={form.strategyId === 'volatility_expansion'}><option value="perpetual">BTC-PERPETUAL</option><option value="spot">BTC_USDC spot</option></select><small>Expansão de volatilidade exige BTC-PERPETUAL. A série BTC_USDC permanece usada para saldo e conversão.</small></label>
              <label className="backtest-field"><span>Moeda de liquidação</span><select value={form.settlementCurrency} onChange={event => setField('settlementCurrency', event.target.value as FormState['settlementCurrency'])}><option value="BTC">BTC inversa</option><option value="USDC">USDC linear</option></select></label>
              <label className="backtest-field"><span>Contratos-base por perna</span><input type="number" min="1" max="100000" step="1" value={form.contracts} onChange={event => setField('contracts', Number(event.target.value))} required /></label>
              {form.strategyId === 'volatility_expansion' && <label className="backtest-field"><span>Orçamento máximo de débito por operação (%)</span><input type="number" min="0.1" max="100" step="0.1" value={form.riskBudgetPct} onChange={event => setField('riskBudgetPct', Number(event.target.value))} required /><small>Reduz contratos quando necessário e rejeita a entrada se um contrato exceder o limite ou o saldo de liquidação.</small></label>}
              <label className="backtest-field"><span>Vencimento-alvo (dias)</span><input type="number" min="1" max="365" step="1" value={form.targetDteDays} onChange={event => setField('targetDteDays', Number(event.target.value))} required /></label>
              <label className="backtest-field"><span>DTE mínimo</span><input type="number" min="1" max="365" step="1" value={form.minDteDays} onChange={event => setField('minDteDays', Number(event.target.value))} required /></label>
              <label className="backtest-field"><span>DTE máximo</span><input type="number" min="1" max="730" step="1" value={form.maxDteDays} onChange={event => setField('maxDteDays', Number(event.target.value))} required /></label>
              <label className="backtest-field"><span>Ajuste de moneyness (%)</span><input type="number" min="-20" max="20" step="0.1" value={form.moneynessAdjustmentPct} onChange={event => setField('moneynessAdjustmentPct', Number(event.target.value))} required /><small>Desloca todas as pernas mantendo a distância definida pela estrutura.</small></label>
              <label className="backtest-field"><span>Saldo inicial em BTC</span><input type="number" min="0" step="any" value={form.initialBtc} onChange={event => setField('initialBtc', Number(event.target.value))} required /></label>
              <label className="backtest-field"><span>Saldo inicial em USDC</span><input type="number" min="0" step="any" value={form.initialQuote} onChange={event => setField('initialQuote', Number(event.target.value))} required /></label>
              <label className="backtest-field"><span>Taxa por prêmio (%)</span><input type="number" min="0" max="10" step="0.001" value={form.feeRatePct} onChange={event => setField('feeRatePct', Number(event.target.value))} required /><small>Padrão 0; configure a taxa da conta antes de comparar resultados.</small></label>
              <label className="backtest-field"><span>Slippage (bps)</span><input type="number" min="0" max="1000" step="0.1" value={form.slippageBps} onChange={event => setField('slippageBps', Number(event.target.value))} required /></label>
              <label className="backtest-field"><span>Idade máxima da última negociação (min)</span><input type="number" min="1" max="1440" step="1" value={form.maxMarkAgeMinutes} onChange={event => setField('maxMarkAgeMinutes', Number(event.target.value))} required /><small>Marcações antigas ficam indisponíveis; não são substituídas pelo preço atual.</small></label>
            </div>}
          </section>
          <div className="backtest-execution-note">{form.asset === 'spot' ? catalog.execution.rule : catalog.execution.option_multileg} {catalog.execution.zero_volume} As curvas preservam execuções e parâmetros de cada teste.</div>
          </>}
        </>}
        {error && <div className="backtest-inline-error" role="alert">{error}</div>}
        <div className="backtest-modal-actions"><button type="button" onClick={() => setDialogOpen(false)}>Cancelar</button>{selectedPreset && <button type="submit" disabled={saving || !catalog}>{saving ? 'Iniciando…' : editingRunId ? 'Salvar e executar' : 'Criar backtest'}</button>}</div>
      </form>
    </dialog>
  </section>;
}

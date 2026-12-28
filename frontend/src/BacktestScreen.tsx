type Props = { onBack: () => void };

function PerformanceChart({ variant }: { variant: 'spot' | 'options' }) {
  const first = variant === 'spot'
    ? 'M0 145 C45 138 54 100 96 116 S145 169 188 145 S242 116 275 132 S323 162 361 122 S420 92 447 107 S496 134 523 91 S581 62 620 72 S680 92 720 40'
    : 'M0 176 C32 164 58 129 94 143 S143 188 183 163 S228 143 255 157 S307 119 337 112 S374 176 410 145 S447 125 474 147 S516 177 547 133 S592 103 619 113 S673 130 720 84';
  const second = variant === 'spot'
    ? 'M0 166 C42 148 59 166 91 141 S141 136 177 150 S231 163 263 137 S317 131 349 143 S402 159 430 130 S481 112 514 124 S566 139 590 105 S650 90 720 69'
    : 'M0 192 C39 167 62 185 96 171 S144 153 179 177 S230 164 262 142 S319 146 344 129 S383 140 412 163 S459 159 485 173 S533 156 562 144 S615 161 650 136 S691 125 720 119';
  const third = variant === 'spot'
    ? 'M0 129 C28 145 46 111 73 120 S116 139 148 123 S199 101 229 129 S280 167 315 153 S360 105 391 113 S440 139 471 111 S524 79 552 97 S604 117 633 82 S683 60 720 52'
    : 'M0 155 C35 133 66 161 91 149 S141 118 168 139 S203 159 238 135 S287 121 315 133 S355 150 385 122 S427 93 458 117 S510 134 536 110 S580 127 604 113 S670 94 720 101';
  return <svg className="backtest-chart" viewBox="0 0 760 230" role="img" aria-label={variant === 'spot' ? 'Gráfico ilustrativo de desempenho do Bitcoin à vista' : 'Gráfico ilustrativo de desempenho de opções de Bitcoin'} preserveAspectRatio="none">
    {[28, 72, 116, 160, 204].map(y => <line key={y} x1="42" x2="748" y1={y} y2={y} className="backtest-gridline" />)}
    {[42, 218, 394, 570, 748].map(x => <line key={x} y1="12" y2="204" x1={x} x2={x} className="backtest-gridline backtest-grid-vertical" />)}
    <text x="2" y="31">+20%</text><text x="10" y="119">0%</text><text x="2" y="207">−20%</text>
    <text x="42" y="226">Jan</text><text x="210" y="226">Fev</text><text x="386" y="226">Mar</text><text x="562" y="226">Abr</text><text x="724" y="226">Mai</text>
    <path d={third} className="backtest-series backtest-series-muted"/><path d={second} className="backtest-series backtest-series-alt"/><path d={first} className="backtest-series backtest-series-main"/>
  </svg>;
}

function TestRow({ name, detail, result, direction }: { name: string; detail: string; result: string; direction: 'up' | 'down' }) {
  return <article className="backtest-test-row">
    <div className="backtest-test-copy"><h3>{name}</h3><span>{detail}</span></div>
    <div className={`backtest-test-result ${direction}`}><span aria-hidden="true">{direction === 'up' ? '▲' : '▼'}</span>{result}</div>
  </article>;
}

export default function BacktestScreen({ onBack }: Props) {
  return <section className="backtest-screen" aria-labelledby="backtest-title">
    <div className="backtest-screen-top"><div><h1 id="backtest-title">Backtesting</h1><p>Desempenho dos testes simulados</p></div><button type="button" className="backtest-new" disabled aria-label="Novo backtest — disponível após a implementação do simulador">+ Novo backtest</button></div>
    <div className="backtest-layout">
      <div className="backtest-charts">
        <section className="backtest-market" aria-labelledby="spot-title"><div className="backtest-section-heading"><h2 id="spot-title">Bitcoin à vista</h2><span>Retorno acumulado · período de teste</span></div><PerformanceChart variant="spot"/><div className="backtest-legend"><span><i className="legend-dot main"/>Teste 1</span><span><i className="legend-dot alt"/>Teste 2</span><span><i className="legend-dot muted"/>Teste 3</span></div></section>
        <section className="backtest-market" aria-labelledby="options-title"><div className="backtest-section-heading"><h2 id="options-title">Opções de Bitcoin</h2><span>Retorno acumulado · período de teste</span></div><PerformanceChart variant="options"/><div className="backtest-legend"><span><i className="legend-dot main"/>Teste 1</span><span><i className="legend-dot alt"/>Teste 2</span><span><i className="legend-dot muted"/>Teste 3</span></div></section>
      </div>
      <aside className="backtest-tests" aria-label="Testes salvos"><div className="backtest-tests-heading"><h2>Testes salvos</h2><span>3</span></div><TestRow name="Teste 1" detail="Tendência · BTC spot" result="+12,4%" direction="up"/><TestRow name="Teste 2" detail="Reversão · BTC spot" result="−4,8%" direction="down"/><TestRow name="Teste 3" detail="Call spread · Opções BTC" result="+8,2%" direction="up"/><div className="backtest-empty-hint">Os resultados exibidos são apenas exemplos de layout.</div></aside>
    </div>
    <div className="backtest-footer"><span>Período ilustrativo · 01 jan — 30 mai 2025</span><button type="button" onClick={onBack}>Voltar ao gráfico</button></div>
  </section>;
}

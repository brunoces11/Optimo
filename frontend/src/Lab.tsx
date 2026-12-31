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

export default function Lab() {
  return <main className="lab">
    <header className="lab-header"><strong>OPTIMO</strong><span>Lab</span><span className="lab-caption">Prévia visual · dados ilustrativos</span></header>
    <div className="lab-workspace">
      <aside className="lab-toolbar" aria-label="Períodos ilustrativos"><span>15m</span><span>30m</span><span>1h</span><span>2h</span><span>4h</span><span>8h</span><span>12h</span><span>1d</span><span>1w</span></aside>
      <section className="lab-chart" aria-label="Canvas de preços ilustrativo">
        <div className="lab-chart-title">BTC perpetual <span>· 1h</span></div>
        <svg className="lab-candles" viewBox="0 0 1200 600" preserveAspectRatio="none" aria-hidden="true">
          <g stroke="#40d693" fill="#40d693"><path d="M65 440V350 M145 405V300 M225 375V270 M385 380V280 M465 340V230 M625 315V210 M705 275V170 M865 270V160 M945 230V130 M1105 210V95"/><path d="M56 375h18v40H56z M136 320h18v55h-18z M216 285h18v60h-18z M376 300h18v55h-18z M456 245h18v65h-18z M616 225h18v65h-18z M696 185h18v65h-18z M856 175h18v65h-18z M936 145h18v55h-18z M1096 110h18v65h-18z"/></g>
          <g stroke="#ef5350" fill="#ef5350"><path d="M305 285V390 M545 240V335 M785 180V285 M1025 140V245"/><path d="M296 305h18v55h-18z M536 255h18v55h-18z M776 195h18v60h-18z M1016 155h18v60h-18z"/></g>
        </svg>
        <div className="lab-option-card" aria-label="Card de opções do Lab">
          <table><tbody><tr><th colSpan={3}>Venc. 29/01/2027</th></tr>{rows.map(([strike, value]) => <tr key={strike}><td>P</td><td>{strike}</td><td className="lab-card-up">▲ {value}</td></tr>)}</tbody></table>
        </div>
        <div className="lab-future-card" aria-label="Card futuro de opções do Lab">
          <table aria-label="Opções com vencimento e valor projetado"><tbody>{futureRows.map(({ type, expiry, strike, value }) => <tr key={`${type}-${expiry}-${strike}`}><td className="lab-future-type">{type}</td><td>{expiry}</td><td>{strike}</td><td className="lab-future-up">▲ {value}</td></tr>)}</tbody></table>
        </div>
      </section>
    </div>
  </main>;
}

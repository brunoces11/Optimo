"""API e interface web para a plataforma gráfica."""
import math
import os
from pathlib import Path
import sqlite3
from typing import Annotated, Any, Literal
from fastapi import FastAPI, HTTPException, Query, Request, WebSocket
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from dados_grafico import CandleStore, DadosAlterados
from layouts_grafico import Layout, LayoutConflict, load_layout, save_layout
from tempo_real import pagina_atual
from opcoes_sob_demanda import catalogo, resumos, negocios, candle_opcao, candle_diario_opcao, transmitir, transmitir_cadeia, projetar_opcoes
import backtest_store
from backtest_runner import BacktestWorker
from backtest_service import catalog as backtest_catalog, normalize_config
from dashboard_pesquisa import load_dashboard

app = FastAPI(title='Optimo')
store = CandleStore()
backtest_worker = BacktestWorker()
frontend_dist = Path(__file__).resolve().parent / 'frontend' / 'dist'


@app.on_event('startup')
def start_backtest_worker():
    backtest_worker.start()


@app.on_event('shutdown')
def stop_backtest_worker():
    backtest_worker.stop()


class PedidoProjecao(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)
    instrumentos: list[Annotated[str, Field(min_length=1, max_length=100)]] = Field(min_length=1, max_length=100)
    instante: float = Field(gt=0, le=253402300799)
    preco_btc: float = Field(gt=0)


class PedidoBacktest(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)
    name: str = Field(min_length=1, max_length=120)
    config: dict[str, Any]


class ControleBacktest(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    action: Literal['pause', 'resume', 'cancel']


def _backtest_public(run: dict[str, Any], *, include_config: bool = False) -> dict[str, Any]:
    result = {key: run.get(key) for key in ('id', 'name', 'status', 'progress', 'cursor_ms',
             'created_ms', 'updated_ms', 'error', 'result')}
    metrics = result['result']
    if isinstance(metrics, dict):
        metrics = dict(metrics)
        initial_equity = metrics.get('initial_equity_quote')
        if initial_equity is None:
            initial_equity = (run.get('checkpoint') or {}).get('initial_equity_quote')
        try:
            initial_equity = float(initial_equity) if initial_equity is not None else None
            realized_pnl = metrics.get('realized_pnl_quote')
            realized_pnl = float(realized_pnl) if realized_pnl is not None else None
        except (TypeError, ValueError, OverflowError):
            initial_equity = realized_pnl = None
        if initial_equity is not None and not math.isfinite(initial_equity):
            initial_equity = None
        if realized_pnl is not None and not math.isfinite(realized_pnl):
            realized_pnl = None
        if initial_equity is not None:
            metrics['initial_equity_quote'] = initial_equity
        if metrics.get('realized_pnl_available') is True and realized_pnl is not None:
            metrics['realized_pnl_return_pct'] = (
                realized_pnl / initial_equity * 100 if initial_equity is not None and initial_equity > 0 else None)
        elif run.get('status') == 'completed' and metrics.get('closed_trades') == 0 and initial_equity is not None and initial_equity > 0:
            # Backfill completed no-trade runs whose older result schema stored no realized P&L.
            metrics['realized_pnl_quote'] = 0.0
            metrics['realized_pnl_available'] = True
            metrics['realized_pnl_return_pct'] = 0.0
        result['result'] = metrics
    if include_config:
        result['config'] = run['config']
    return result


def _check_write_origin(request: Request) -> None:
    origin = request.headers.get('origin')
    allowed = {'http://127.0.0.1:5173', 'http://localhost:5173'}
    allowed.update(item.strip() for item in os.environ.get('OPTIMO_ALLOWED_ORIGINS', '').split(',') if item.strip())
    if origin and origin not in allowed:
        raise HTTPException(status_code=403, detail='Origem não autorizada.')


@app.get('/api/backtests/catalog')
def backtests_catalog():
    return backtest_catalog()


@app.get('/api/backtests')
def list_backtests():
    try:
        return {'items': [_backtest_public(item, include_config=True) for item in backtest_store.list_runs()]}
    except (OSError, ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail='Não foi possível carregar os backtests salvos.') from exc


@app.post('/api/backtests', status_code=201)
def create_backtest(pedido: PedidoBacktest, request: Request):
    _check_write_origin(request)
    try:
        config = normalize_config(pedido.config)
        key = request.headers.get('idempotency-key')
        if key is not None and (not key.strip() or len(key) > 200):
            raise ValueError('Chave de idempotência inválida.')
        run = backtest_store.create_run(pedido.name, config, idempotency_key=key)
        backtest_worker.wake()
        return _backtest_public(run, include_config=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (OSError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail='Não foi possível criar o backtest.') from exc


@app.get('/api/backtests/{run_id}')
def get_backtest(run_id: str):
    try:
        run = backtest_store.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail='Backtest não encontrado.')
        return _backtest_public(run, include_config=True)
    except HTTPException:
        raise
    except (OSError, ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail='Não foi possível carregar o backtest.') from exc


@app.delete('/api/backtests/{run_id}')
def delete_backtest(run_id: str, request: Request):
    _check_write_origin(request)
    try:
        if not backtest_store.delete_run(run_id):
            raise HTTPException(status_code=404, detail='Backtest não encontrado.')
        return {'id': run_id, 'deleted': True}
    except HTTPException:
        raise
    except backtest_store.ActiveBacktestError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (OSError, RuntimeError, sqlite3.Error) as exc:
        raise HTTPException(status_code=503, detail='Não foi possível excluir o backtest.') from exc


@app.get('/api/backtests/{run_id}/results')
def get_backtest_results(run_id: str, points_after: int = Query(-1, ge=-1),
                         point_limit: int = Query(1000, ge=1, le=2000),
                         trade_offset: int = Query(0, ge=0), trade_limit: int = Query(100, ge=1, le=500)):
    try:
        result = backtest_store.results_page(run_id, points_after=points_after,
            point_limit=point_limit, trade_offset=trade_offset, trade_limit=trade_limit)
        if result is None:
            raise HTTPException(status_code=404, detail='Backtest não encontrado.')
        return result
    except HTTPException:
        raise
    except (OSError, ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail='Não foi possível carregar os resultados.') from exc


@app.get('/api/backtests/{run_id}/results/curve')
def get_backtest_curve(run_id: str, point_limit: int = Query(1500, ge=100, le=5000)):
    try:
        result = backtest_store.result_curve(run_id, point_limit=point_limit)
        if result is None:
            raise HTTPException(status_code=404, detail='Backtest não encontrado.')
        return result
    except HTTPException:
        raise
    except (OSError, ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail='Não foi possível carregar a curva do backtest.') from exc


@app.post('/api/backtests/{run_id}/control')
def control_backtest(run_id: str, pedido: ControleBacktest, request: Request):
    _check_write_origin(request)
    try:
        run = backtest_store.request_control(run_id, pedido.action)
        if run is None:
            raise HTTPException(status_code=404, detail='Backtest não encontrado.')
        backtest_worker.wake()
        return _backtest_public(run, include_config=True)
    except HTTPException:
        raise
    except (OSError, ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail='Não foi possível alterar o estado do backtest.') from exc


@app.post('/api/opcoes/projecao')
def projecao_opcoes(pedido: PedidoProjecao):
    try:
        return projetar_opcoes(pedido.instrumentos, pedido.instante, pedido.preco_btc)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (OSError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get('/api/layout')
def get_layout():
    try:
        return load_layout()
    except (OSError, ValueError, ValidationError) as exc:
        raise HTTPException(status_code=503, detail='Não foi possível ler o layout salvo.') from exc


@app.put('/api/layout')
def put_layout(layout: Layout, request: Request):
    origin = request.headers.get('origin')
    allowed_origins = {'http://127.0.0.1:5173', 'http://localhost:5173'}
    allowed_origins.update(item.strip() for item in os.environ.get('OPTIMO_ALLOWED_ORIGINS', '').split(',') if item.strip())
    if origin and origin not in allowed_origins:
        raise HTTPException(status_code=403, detail='Origem não autorizada.')
    try:
        return save_layout(layout)
    except LayoutConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (OSError, ValueError, ValidationError) as exc:
        raise HTTPException(status_code=503, detail='Não foi possível salvar o layout.') from exc


@app.get('/api/health')
def health():
    return {'status': 'ok'}


@app.get('/api/opcoes/catalogo')
def catalogo_opcoes(atualizar: bool = False):
    try:
        return catalogo(atualizar=atualizar)
    except (OSError, ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get('/api/opcoes/resumos')
def resumos_opcoes(moeda: Literal['BTC', 'USDC']):
    try:
        return resumos(moeda)
    except (OSError, ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get('/api/opcoes/negocios')
def negocios_opcoes(instrumento: str = Query(max_length=100), antes: int | None = Query(None, ge=1), limite: int = Query(100, ge=1, le=500)):
    try:
        return negocios(instrumento, antes, limite)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (OSError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get('/api/opcoes/candle')
def candle_opcoes(instrumento: str = Query(max_length=100), inicio: int = Query(ge=0),
                  resolucao: Literal['15M', '30M', '1H', '2H', '4H', '8H', '12H', '1D', '1W'] = '1D'):
    try:
        return candle_opcao(instrumento, inicio, resolucao)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (OSError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get('/api/opcoes/diario')
def diario_opcoes(instrumento: str = Query(max_length=100), instante: int = Query(ge=0),
                  fuso: Literal['UTC', 'America/Sao_Paulo'] = 'UTC'):
    try:
        return candle_diario_opcao(instrumento, instante, fuso)
    except (ValueError, OverflowError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (OSError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.websocket('/api/opcoes/ao-vivo')
async def opcoes_ao_vivo(websocket: WebSocket, instrumento: str):
    await transmitir(websocket, instrumento)


@app.websocket('/api/opcoes/cadeia-ao-vivo')
async def cadeia_opcoes_ao_vivo(websocket: WebSocket, vencimento: int):
    await transmitir_cadeia(websocket, vencimento)


@app.get('/api/live-candles')
def live_candles(resolution: Literal['15M', '30M', '1H', '2H', '4H', '8H', '12H', '1D', '1W'] = '1D',
                 limit: int = Query(2000, ge=1, le=2000), before: int | None = Query(None, ge=0),
                 version: str | None = None):
    try:
        return pagina_atual(resolution, limit, before, version)
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=503, detail=f'Dados atuais indisponíveis: {exc}') from exc


@app.get('/api/candles')
def candles(resolution: Literal['15M', '30M', '1H', '2H', '4H', '8H', '12H', '1D', '1W'] = '1D', limit: int = Query(2000, ge=1, le=2000),
            before: int | None = Query(None, ge=0), version: str | None = None):
    try:
        return store.pagina(resolution, limit, before, version)
    except DadosAlterados as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=503, detail=f'Dados indisponíveis: {exc}') from exc


@app.get('/api/dash/pesquisa')
def dash_pesquisa():
    try:
        return load_dashboard()
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(status_code=503, detail=f'Pesquisa indisponível: {exc}') from exc


@app.get('/dash', include_in_schema=False)
@app.get('/dash/', include_in_schema=False)
def dash_page():
    index = frontend_dist / 'index.html'
    if not index.is_file():
        raise HTTPException(status_code=503, detail='Frontend compilado indisponível.')
    return FileResponse(index)


if frontend_dist.is_dir():
    app.mount('/', StaticFiles(directory=frontend_dist, html=True), name='frontend')

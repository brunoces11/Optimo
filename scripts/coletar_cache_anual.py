"""Preenche o cache Deribit de um ano usando o coletor do projeto."""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import backtest_data
import backtest_store
import cache_historico_deribit as collector
from deribit_resolutions import REQUESTED_HISTORY_RESOLUTIONS, ceil_interval, floor_interval


DAY_MS = 86_400_000
WINDOW_DAYS = 365
CHUNK_DAYS = 30


def load_catalog(database: Path) -> tuple[list[dict], bool]:
    instruments: dict[str, dict] = {}
    if database.is_file():
        with sqlite3.connect(f'{database.resolve().as_uri()}?mode=ro', uri=True) as db:
            table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='market_history_instruments'").fetchone()
            if table:
                for metadata, creation in db.execute(
                        "SELECT metadata_json,creation_ms FROM market_history_instruments WHERE market='options'"):
                    item = json.loads(metadata)
                    if creation is not None and (not item.get('observed_ms') or creation < item['observed_ms']):
                        item['observed_ms'] = creation
                    instruments[item['instrument_name']] = item

    def merge(items: list[dict]) -> None:
        for item in items:
            current = instruments.get(item['instrument_name'])
            if current is None or item['observed_ms'] < current.get('observed_ms', item['observed_ms']):
                instruments[item['instrument_name']] = item

    merge(backtest_data.local_option_universe())
    catalog_incomplete = False
    try:
        live = backtest_data.live_option_universe()
        catalog_incomplete = any(item.get('catalog_incomplete') for item in live)
        merge(live)
    except backtest_data.DataUnavailable as exc:
        catalog_incomplete = True
        print(f'Catálogo remoto indisponível: {exc}', flush=True)
    if not instruments:
        raise RuntimeError('Nenhum contrato de opção disponível no catálogo.')
    options = [item for item in instruments.values()
               if item.get('settlement_currency') in {'BTC', 'USDC'}]
    options.sort(key=lambda item: (item.get('observed_ms') or 0, item['instrument_name']), reverse=True)
    return options, catalog_incomplete


def load_spans(database: Path) -> dict[tuple[str, str, str], list[tuple[int, int]]]:
    spans: dict[tuple[str, str, str], list[tuple[int, int]]] = defaultdict(list)
    if not database.is_file():
        return spans
    with sqlite3.connect(f'{database.resolve().as_uri()}?mode=ro', uri=True) as db:
        table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='backtest_data_pages'").fetchone()
        if table:
            for market, instrument, resolution, start, end in db.execute(
                    "SELECT market,instrument,resolution,start_ms,end_ms FROM backtest_data_pages "
                    "WHERE market IN ('options','perpetual') ORDER BY start_ms,end_ms"):
                spans[market, instrument, resolution].append((start, end))
    return spans


def has_gaps(spans: dict, market: str, item: dict, start: int, end: int) -> bool:
    first = max(start, item.get('observed_ms') or start)
    last = min(end, item.get('expiration_ms') or end)
    if last <= first:
        return False
    for resolution in REQUESTED_HISTORY_RESOLUTIONS:
        cursor = ceil_interval(first, resolution)
        limit = floor_interval(last, resolution)
        if cursor >= limit:
            continue
        for page_start, page_end in spans.get((market, item['instrument_name'], resolution), ()):
            if page_end <= cursor:
                continue
            if page_start > cursor:
                break
            cursor = max(cursor, page_end)
            if cursor >= limit:
                break
        if cursor < limit:
            return True
    return False


def format_time(timestamp_ms: int) -> str:
    return datetime.fromtimestamp(timestamp_ms / 1000, timezone.utc).isoformat()


def main() -> int:
    parser = argparse.ArgumentParser(description='Completa um ano de cache de opções e BTC-PERPETUAL da Deribit.')
    parser.add_argument('--db', type=Path, default=collector.DEFAULT_DATABASE, help='Caminho do banco SQLite.')
    parser.add_argument('--max-cache-mb', type=int, default=backtest_store.DEFAULT_CACHE_MAX_MB,
                        help='Limite do conteúdo compactado em MiB (padrão: 1500).')
    args = parser.parse_args()
    if args.max_cache_mb <= 0:
        parser.error('--max-cache-mb deve ser positivo para proteger o cache existente.')

    end = floor_interval(time.time_ns() // 1_000_000, '15M')
    start = end - WINDOW_DAYS * DAY_MS
    print(f'Janela UTC: {format_time(start)} até {format_time(end)} (fim exclusivo).', flush=True)
    print('Intervalos: 15M, 30M, 1H, 2H e 4H. Páginas sem dados não representam preços.', flush=True)
    options, catalog_incomplete = load_catalog(args.db)
    if catalog_incomplete:
        print('AVISO: catálogo remoto parcial; será necessário executar novamente.', flush=True)
    spans = load_spans(args.db)
    perpetual = {'instrument_name': collector.PERPETUAL}
    errors = 0
    empty = 0
    original_universe = backtest_data.option_universe
    chunk_end = end
    try:
        while chunk_end > start:
            chunk_start = max(start, floor_interval(chunk_end - CHUNK_DAYS * DAY_MS, '4H'))
            selected = [item for item in options if has_gaps(spans, 'options', item, chunk_start, chunk_end)]
            markets = []
            if has_gaps(spans, 'perpetual', perpetual, chunk_start, chunk_end):
                markets.append('perpetual')
            if selected:
                markets.append('options')
            print(f'Período {format_time(chunk_start)} a {format_time(chunk_end)}: '
                  f'{len(selected)} opções pendentes; mercados: {", ".join(markets) or "já cobertos"}.', flush=True)
            if markets:
                backtest_data.option_universe = lambda: selected
                result = collector.collect_history(path=args.db, start_ms=chunk_start, end_ms=chunk_end,
                    resolutions=REQUESTED_HISTORY_RESOLUTIONS, markets=tuple(markets),
                    currencies=('BTC', 'USDC'), max_cache_mb=args.max_cache_mb)
                errors += result['pages_failed']
                empty += result['pages_empty']
                catalog_incomplete = catalog_incomplete or result['catalog_incomplete']
                spans = load_spans(args.db)
                if any('Limite explícito do cache excedido' in error for error in result['errors']):
                    print('Limite de conteúdo atingido; coleta interrompida e páginas anteriores preservadas.', flush=True)
                    return 1
            chunk_end = chunk_start
    finally:
        backtest_data.option_universe = original_universe

    missing_options = sum(has_gaps(spans, 'options', item, start, end) for item in options)
    missing_perpetual = has_gaps(spans, 'perpetual', perpetual, start, end)
    print(f'Conferência de páginas: {missing_options} opções pendentes; '
          f'perpétuo {"pendente" if missing_perpetual else "coberto"}; '
          f'{errors} falhas e {empty} páginas sem dados nesta execução.', flush=True)
    print('Cobertura de páginas não garante candles em todos os intervalos; '
          'o catálogo pode não conter todos os contratos históricos.', flush=True)
    return 1 if errors or missing_options or missing_perpetual or catalog_incomplete else 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print('\nColeta interrompida. Execute novamente para retomar as páginas pendentes.', file=sys.stderr)
        raise SystemExit(130)
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        print(f'Coleta interrompida: {exc}', file=sys.stderr)
        raise SystemExit(1)

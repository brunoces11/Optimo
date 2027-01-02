"""Preenche o cache Deribit de um ano usando o coletor do projeto."""
from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import closing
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


def load_catalog(database: Path, *, remote: bool = True) -> tuple[list[dict], bool]:
    instruments: dict[str, dict] = {}
    if database.is_file():
        with closing(sqlite3.connect(f'{database.resolve().as_uri()}?mode=ro', uri=True)) as db:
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
        live = backtest_data.live_option_universe() if remote else []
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
    with closing(sqlite3.connect(f'{database.resolve().as_uri()}?mode=ro', uri=True)) as db:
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


def missing_ranges(spans: list[tuple[int, int]], start: int, end: int) -> list[tuple[int, int]]:
    """Return only uncovered portions of an aligned half-open interval."""
    missing = []
    cursor = start
    for page_start, page_end in spans:
        if page_end <= cursor:
            continue
        if page_start >= end:
            break
        if page_start > cursor:
            missing.append((cursor, min(page_start, end)))
        cursor = max(cursor, page_end)
        if cursor >= end:
            break
    if cursor < end:
        missing.append((cursor, end))
    return missing


def page_gaps(database: Path, market: str, instrument: str, resolution: str,
              start: int, end: int) -> list[tuple[int, int]]:
    with closing(sqlite3.connect(f'{database.resolve().as_uri()}?mode=ro', uri=True, timeout=30)) as db:
        rows = db.execute(
            'SELECT start_ms,end_ms FROM backtest_data_pages WHERE market=? AND instrument=? '
            'AND resolution=? AND start_ms<? AND end_ms>? ORDER BY start_ms,end_ms',
            (market, instrument, resolution, end, start)).fetchall()
    return missing_ranges(rows, start, end)


def make_plan(options: list[dict], spans: dict, start: int, end: int) -> list[tuple[int, int, list[dict], bool]]:
    plan = []
    chunk_end = end
    perpetual = {'instrument_name': collector.PERPETUAL}
    while chunk_end > start:
        chunk_start = max(start, floor_interval(chunk_end - CHUNK_DAYS * DAY_MS, '4H'))
        selected = [item for item in options if has_gaps(spans, 'options', item, chunk_start, chunk_end)]
        pending_perpetual = has_gaps(spans, 'perpetual', perpetual, chunk_start, chunk_end)
        plan.append((chunk_start, chunk_end, selected, pending_perpetual))
        chunk_end = chunk_start
    return plan


def describe_plan(plan: list, options: list[dict], spans: dict, start: int, end: int, label: str) -> int:
    pending_options = sum(has_gaps(spans, 'options', item, start, end) for item in options)
    pending_perpetual = has_gaps(spans, 'perpetual', {'instrument_name': collector.PERPETUAL}, start, end)
    units = sum(len(selected) + int(perpetual) for _, _, selected, perpetual in plan)
    print(f'{label}: {len(options)} contratos conhecidos; {len(options) - pending_options} sem lacunas '
          f'e {pending_options} com lacunas; perpétuo {"pendente" if pending_perpetual else "coberto"}.', flush=True)
    print(f'Trabalho pendente: {units} unidades (contrato/período de até 30 dias). '
          'Páginas indisponíveis contam como consultadas, não como preços.', flush=True)
    return units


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
    print(f'Janela móvel UTC: {format_time(start)} até {format_time(end)} (fim exclusivo).', flush=True)
    print(f'Banco: {args.db}. Intervalos: 15M, 30M, 1H, 2H e 4H.', flush=True)
    spans = load_spans(args.db)
    options, _ = load_catalog(args.db, remote=False)
    plan = make_plan(options, spans, start, end)
    describe_plan(plan, options, spans, start, end, 'Diagnóstico local inicial')
    print('Consultando catálogo remoto; novos contratos podem alterar o total...', flush=True)
    options, catalog_incomplete = load_catalog(args.db)
    if catalog_incomplete:
        print('AVISO: catálogo remoto parcial; o universo de contratos pode estar incompleto.', flush=True)
    spans = load_spans(args.db)
    plan = make_plan(options, spans, start, end)
    total = describe_plan(plan, options, spans, start, end, 'Diagnóstico atualizado')
    errors = empty = done = 0
    started = time.monotonic()
    original_universe = backtest_data.option_universe
    original_chart = backtest_data._chart_page
    original_derive = collector._derive_option_pages
    original_print = getattr(collector, 'print', None)
    current = None
    current_event = None

    def report() -> None:
        elapsed = time.monotonic() - started
        eta = elapsed * (total - done) / done if done else None
        estimate = f'{eta / 60:.1f} min' if eta is not None else 'calculando'
        print(f'Progresso: {done}/{total} unidades processadas ({100 * done / total if total else 100:.1f}%); '
              f'estimativa restante: {estimate}. Falhas: {errors}.', flush=True)
        event = current_event or {}
        period_start = event.get('start_ms', chunk_start)
        period_end = event.get('end_ms', chunk_end)
        print(f'Registro: {current}; período UTC {format_time(period_start)} até {format_time(period_end)}; '
              f'intervalo {event.get("resolution", "-")}; status {event.get("status", "-")}; '
              f'candles {event.get("candles", "-")}.', flush=True)

    def chart_gaps(market, instrument, resolution, page_start, page_end, **kwargs):
        for gap_start, gap_end in page_gaps(args.db, market, instrument, resolution, page_start, page_end):
            original_chart(market, instrument, resolution, gap_start, gap_end, **kwargs)
        return original_chart(market, instrument, resolution, page_start, page_end, **kwargs)

    def derive_gaps(*, instrument, resolution, start_ms, end_ms, source_candles, path, max_cache_bytes):
        pages = []
        for gap_start, gap_end in page_gaps(args.db, 'options', instrument, resolution, start_ms, end_ms):
            pages.extend(original_derive(instrument=instrument, resolution=resolution, start_ms=gap_start,
                end_ms=gap_end, source_candles=source_candles, path=path, max_cache_bytes=max_cache_bytes))
        return pages

    def progress_print(message, *args, **kwargs):
        nonlocal current, current_event, done
        try:
            event = json.loads(message)
        except (TypeError, ValueError):
            print(message, *args, **kwargs)
            return
        if not isinstance(event, dict) or 'instrument' not in event:
            return
        instrument = event['instrument']
        if current is not None and instrument != current:
            done += 1
            report()
        current = instrument
        current_event = event
        if event.get('status') == 'failed':
            print(f'Falha: {instrument} {event.get("resolution")}: {event.get("error")}', flush=True)

    try:
        backtest_data._chart_page = chart_gaps
        collector._derive_option_pages = derive_gaps
        collector.print = progress_print
        for chunk_start, chunk_end, selected, pending_perpetual in plan:
            markets = (('perpetual',) if pending_perpetual else ()) + (('options',) if selected else ())
            if not markets:
                continue
            print(f'Coletando {format_time(chunk_start)} a {format_time(chunk_end)}: '
                  f'{len(selected)} opções; perpétuo {"pendente" if pending_perpetual else "coberto"}.', flush=True)
            current = None
            current_event = None
            backtest_data.option_universe = lambda: selected
            result = collector.collect_history(path=args.db, start_ms=chunk_start, end_ms=chunk_end,
                resolutions=REQUESTED_HISTORY_RESOLUTIONS, markets=markets,
                currencies=('BTC', 'USDC'), max_cache_mb=args.max_cache_mb)
            errors += result['pages_failed']
            empty += result['pages_empty']
            catalog_incomplete = catalog_incomplete or result['catalog_incomplete']
            if current is not None:
                done += 1
                report()
            if any('Limite explícito do cache excedido' in error for error in result['errors']):
                print('Limite de conteúdo atingido; páginas anteriores preservadas.', flush=True)
                return 1
    finally:
        backtest_data.option_universe = original_universe
        backtest_data._chart_page = original_chart
        collector._derive_option_pages = original_derive
        if original_print is None:
            del collector.print
        else:
            collector.print = original_print

    spans = load_spans(args.db)
    missing_options = sum(has_gaps(spans, 'options', item, start, end) for item in options)
    missing_perpetual = has_gaps(spans, 'perpetual', {'instrument_name': collector.PERPETUAL}, start, end)
    print(f'Conferência final: {missing_options} opções pendentes; '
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

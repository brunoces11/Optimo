"""Incremental six-month cache of Deribit option and BTC perpetual candles."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import time
from typing import Any

import backtest_data
import backtest_store
from deribit_resolutions import (DERIBIT_RESOLUTIONS, MAX_BASE_CANDLES,
                                 HISTORY_WINDOW_DAYS, REQUESTED_HISTORY_RESOLUTIONS, ceil_interval,
                                 floor_interval, interval_seconds)


ROOT = Path(__file__).resolve().parent
DEFAULT_DATABASE = backtest_store.DEFAULT_DATABASE
PERPETUAL = 'BTC-PERPETUAL'


def initialize_history_tables(path: str | Path | None = None) -> None:
    backtest_store.initialize(path)
    with backtest_store.connect(path) as db:
        db.executescript('''
            CREATE TABLE IF NOT EXISTS market_history_instruments (
                market TEXT NOT NULL,
                instrument_name TEXT NOT NULL,
                currency TEXT,
                option_type TEXT,
                strike REAL,
                creation_ms INTEGER,
                expiration_ms INTEGER,
                metadata_json TEXT NOT NULL,
                updated_ms INTEGER NOT NULL,
                PRIMARY KEY (market, instrument_name)
            );
            CREATE TABLE IF NOT EXISTS market_history_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                started_ms INTEGER NOT NULL,
                finished_ms INTEGER,
                start_ms INTEGER NOT NULL,
                end_ms INTEGER NOT NULL,
                resolutions_json TEXT NOT NULL,
                markets_json TEXT NOT NULL,
                instruments_total INTEGER NOT NULL DEFAULT 0,
                pages_ok INTEGER NOT NULL DEFAULT 0,
                pages_empty INTEGER NOT NULL DEFAULT 0,
                pages_failed INTEGER NOT NULL DEFAULT 0,
                last_error TEXT
            );
        ''')


def _parse_datetime(value: str) -> int:
    normalized = value[:-1] + '+00:00' if value.endswith('Z') else value
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError('Use data ISO com fuso, por exemplo 2026-01-01T00:00:00Z.')
    return int(parsed.astimezone(timezone.utc).timestamp() * 1000)


def _save_instrument(item: dict[str, Any], path: str | Path | None) -> None:
    instrument = item['instrument_name']
    if instrument == PERPETUAL:
        market = 'perpetual'
        currency = 'BTC'
        option_type = None
        strike = None
    else:
        market = 'options'
        currency = item.get('settlement_currency')
        option_type = item.get('option_type')
        strike = item.get('strike')
    metadata_json = json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    with backtest_store.connect(path) as db:
        db.execute('''INSERT INTO market_history_instruments
            (market,instrument_name,currency,option_type,strike,creation_ms,expiration_ms,metadata_json,updated_ms)
            VALUES(?,?,?,?,?,?,?,?,?)
            ON CONFLICT(market,instrument_name) DO UPDATE SET
                currency=excluded.currency,option_type=excluded.option_type,strike=excluded.strike,
                creation_ms=MIN(market_history_instruments.creation_ms,excluded.creation_ms),
                expiration_ms=excluded.expiration_ms,metadata_json=excluded.metadata_json,
                updated_ms=excluded.updated_ms''',
            (market, instrument, currency, option_type, strike,
             item.get('observed_ms'), item.get('expiration_ms'), metadata_json,
             time.time_ns() // 1_000_000))


def _record_run(path: str | Path | None, *, start_ms: int, end_ms: int,
                resolutions: list[str], markets: list[str], total: int,
                pages_ok: int, pages_empty: int, pages_failed: int,
                started_ms: int, error: str | None = None) -> int:
    with backtest_store.connect(path) as db:
        cursor = db.execute('''INSERT INTO market_history_runs
            (started_ms,finished_ms,start_ms,end_ms,resolutions_json,markets_json,
             instruments_total,pages_ok,pages_empty,pages_failed,last_error)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
            (started_ms, time.time_ns() // 1_000_000, start_ms, end_ms,
             json.dumps(resolutions), json.dumps(markets), total,
             pages_ok, pages_empty, pages_failed, error))
        return int(cursor.lastrowid)


def _derive_option_pages(*, instrument: str, resolution: str, start_ms: int, end_ms: int,
                         source_candles: list[dict[str, Any]], path: str | Path | None,
                         max_cache_bytes: int) -> list[tuple[int, int, dict[str, Any]]]:
    """Aggregate sparse 15-minute option candles into exact Deribit-aligned buckets."""
    group_size = DERIBIT_RESOLUTIONS[resolution][2]
    step_ms = interval_seconds(resolution) * 1000
    max_groups = max(1, MAX_BASE_CANDLES // group_size)
    max_span = max_groups * step_ms
    source_by_time = {item['time']: item for item in source_candles}
    pages = []
    cursor = start_ms
    while cursor < end_ms:
        page_end = min(end_ms, cursor + max_span)
        grouped: dict[int, list[dict[str, Any]]] = {}
        for timestamp, candle in source_by_time.items():
            timestamp_ms = timestamp * 1000
            bucket = floor_interval(timestamp_ms, resolution)
            if cursor <= bucket < page_end:
                grouped.setdefault(bucket, []).append(candle)
        candles = []
        for bucket, group in sorted(grouped.items()):
            group.sort(key=lambda item: item['time'])
            candles.append({'time': bucket // 1000, 'open': group[0]['open'],
                            'high': max(item['high'] for item in group),
                            'low': min(item['low'] for item in group),
                            'close': group[-1]['close'],
                            'volume': sum(item['volume'] for item in group)})
        status = 'ok' if candles else 'unavailable'
        existing = backtest_store.read_page(market='options', instrument=instrument,
            resolution=resolution, start_ms=cursor, end_ms=page_end, path=path)
        if existing is None:
            backtest_store.save_page(market='options', instrument=instrument,
                resolution=resolution, start_ms=cursor, end_ms=page_end,
                source='Deribit TradingView chart, agregado de velas 15M',
                status=status, version='derived:15M:v1', candles=candles,
                path=path, max_cache_bytes=max_cache_bytes)
            page = {'status': status, 'candles': candles}
        else:
            page = existing
        pages.append((cursor, page_end, page))
        cursor = page_end
    return pages


def collect_history(*, path: str | Path | None = None, start_ms: int | None = None,
                    end_ms: int | None = None, resolutions: tuple[str, ...] = REQUESTED_HISTORY_RESOLUTIONS,
                    markets: tuple[str, ...] = ('perpetual', 'options'), currencies: tuple[str, ...] = ('BTC', 'USDC'),
                    max_cache_mb: int = backtest_store.DEFAULT_CACHE_MAX_MB) -> dict[str, Any]:
    if not resolutions or any(item not in REQUESTED_HISTORY_RESOLUTIONS for item in resolutions):
        raise ValueError('Resoluções históricas inválidas.')
    if not markets or any(item not in {'perpetual', 'options'} for item in markets):
        raise ValueError('Mercados históricos inválidos.')
    if any(item not in {'BTC', 'USDC'} for item in currencies):
        raise ValueError('Moeda de liquidação inválida.')
    if type(max_cache_mb) is not int or max_cache_mb < 0:
        raise ValueError('Limite de cache inválido.')

    now_ms = time.time_ns() // 1_000_000
    end_ms = now_ms if end_ms is None else end_ms
    start_ms = end_ms - HISTORY_WINDOW_DAYS * 86_400_000 if start_ms is None else start_ms
    if type(start_ms) is not int or type(end_ms) is not int or end_ms <= start_ms:
        raise ValueError('Janela histórica inválida.')
    initialize_history_tables(path)
    storage_migration = backtest_store.compress_cached_pages(path=path)
    start_run_ms = time.time_ns() // 1_000_000
    failure_messages: list[str] = []
    options: list[dict[str, Any]] = []
    if 'options' in markets:
        currency_set = set(currencies)
        options = [item for item in backtest_data.option_universe()
                   if item.get('settlement_currency') in currency_set]
        options = list({item['instrument_name']: item for item in options}.values())
    catalog_incomplete = any(item.get('catalog_incomplete') for item in options)
    if catalog_incomplete:
        failure_messages.append('Catálogo público de opções parcial; o universo local pode não conter todos os contratos.')
    instruments: list[dict[str, Any]] = []
    if 'perpetual' in markets:
        instruments.append({'instrument_name': PERPETUAL, 'observed_ms': None,
                            'expiration_ms': None, 'settlement_currency': 'BTC',
                            'source': 'Deribit public/get_tradingview_chart_data'})
    instruments.extend(options)
    for item in instruments:
        _save_instrument(item, path)

    pages_ok = pages_empty = pages_failed = 0
    cache_limit = max_cache_mb * 1024 * 1024 if max_cache_mb else 0
    stop_collection = False
    for item in instruments:
        instrument = item['instrument_name']
        market = 'perpetual' if instrument == PERPETUAL else 'options'
        instrument_start = max(start_ms, item.get('observed_ms') or start_ms)
        instrument_end = min(end_ms, item.get('expiration_ms') or end_ms)
        resolutions_to_fetch = list(resolutions)
        if market == 'options' and '15M' in resolutions:
            base_start = ceil_interval(instrument_start, '15M')
            base_end = floor_interval(instrument_end, '15M')
            base_candles: list[dict[str, Any]] = []
            base_complete = True
            try:
                if base_end > base_start:
                    for page_start, page_end, page in backtest_data.iter_candle_pages(
                            market, instrument, '15M', base_start, base_end,
                            db_path=path, use_cache=True, max_cache_bytes=cache_limit):
                        if page['status'] == 'unavailable':
                            pages_empty += 1
                        else:
                            pages_ok += 1
                            base_candles.extend(page['candles'])
                        print(json.dumps({'instrument': instrument, 'resolution': '15M',
                                          'start_ms': page_start, 'end_ms': page_end,
                                          'status': page['status'], 'candles': len(page['candles'])},
                                         ensure_ascii=False))
            except Exception as exc:
                base_complete = False
                pages_failed += 1
                failure_messages.append(f'{instrument} 15M: {exc}')
                print(json.dumps({'instrument': instrument, 'resolution': '15M',
                                  'status': 'failed', 'error': str(exc)}, ensure_ascii=False))
                if isinstance(exc, ValueError) and 'Limite explícito do cache excedido' in str(exc):
                    stop_collection = True
            if base_complete:
                resolutions_to_fetch.remove('15M')
                for resolution in resolutions_to_fetch:
                    series_start = ceil_interval(instrument_start, resolution)
                    series_end = floor_interval(instrument_end, resolution)
                    if series_end <= series_start:
                        continue
                    try:
                        derived = _derive_option_pages(instrument=instrument,
                            resolution=resolution, start_ms=series_start, end_ms=series_end,
                            source_candles=base_candles, path=path, max_cache_bytes=cache_limit)
                        for page_start, page_end, page in derived:
                            if page['status'] == 'unavailable':
                                pages_empty += 1
                            else:
                                pages_ok += 1
                            print(json.dumps({'instrument': instrument, 'resolution': resolution,
                                              'start_ms': page_start, 'end_ms': page_end,
                                              'status': page['status'], 'candles': len(page['candles']),
                                              'source': 'derived_15M'}, ensure_ascii=False))
                    except Exception as exc:
                        pages_failed += 1
                        failure_messages.append(f'{instrument} {resolution}: {exc}')
                        print(json.dumps({'instrument': instrument, 'resolution': resolution,
                                          'status': 'failed', 'error': str(exc)}, ensure_ascii=False))
                        if isinstance(exc, ValueError) and 'Limite explícito do cache excedido' in str(exc):
                            stop_collection = True
                            break
            if stop_collection:
                break
        if stop_collection:
            break
        if market == 'options' and '15M' in resolutions:
            if stop_collection or base_complete:
                if stop_collection:
                    break
                continue
        for resolution in resolutions_to_fetch:
            series_start = ceil_interval(instrument_start, resolution)
            series_end = floor_interval(instrument_end, resolution)
            if series_end <= series_start:
                continue
            try:
                for page_start, page_end, page in backtest_data.iter_candle_pages(
                        market, instrument, resolution, series_start, series_end,
                        db_path=path, use_cache=True, max_cache_bytes=cache_limit):
                    if page['status'] == 'unavailable':
                        pages_empty += 1
                    else:
                        pages_ok += 1
                    print(json.dumps({'instrument': instrument, 'resolution': resolution,
                                      'start_ms': page_start, 'end_ms': page_end,
                                      'status': page['status'], 'candles': len(page['candles'])},
                                     ensure_ascii=False))
            except Exception as exc:
                pages_failed += 1
                failure_messages.append(f'{instrument} {resolution}: {exc}')
                print(json.dumps({'instrument': instrument, 'resolution': resolution,
                                  'status': 'failed', 'error': str(exc)}, ensure_ascii=False))
                if isinstance(exc, ValueError) and 'Limite explícito do cache excedido' in str(exc):
                    stop_collection = True
                    break
        if stop_collection:
            break

    run_id = _record_run(path, start_ms=start_ms, end_ms=end_ms, resolutions=list(resolutions),
                         markets=list(markets), total=len(instruments), pages_ok=pages_ok,
                         pages_empty=pages_empty, pages_failed=pages_failed,
                         started_ms=start_run_ms,
                         error='; '.join(failure_messages[:20]) if failure_messages else None)
    summary = {'run_id': run_id, 'database': str(path or DEFAULT_DATABASE),
               'window_start_ms': start_ms, 'window_end_ms': end_ms,
               'resolutions': list(resolutions), 'markets': list(markets),
               'instruments': len(instruments), 'pages_ok': pages_ok,
               'pages_empty': pages_empty, 'pages_failed': pages_failed,
               'catalog_incomplete': catalog_incomplete,
               'legacy_cache_compression': storage_migration,
               'complete': pages_failed == 0 and not catalog_incomplete,
               'errors': failure_messages[:20]}
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=DEFAULT_DATABASE)
    parser.add_argument('--start', type=_parse_datetime)
    parser.add_argument('--end', type=_parse_datetime)
    parser.add_argument('--resolution', choices=REQUESTED_HISTORY_RESOLUTIONS, action='append')
    parser.add_argument('--market', choices=('perpetual', 'options'), action='append')
    parser.add_argument('--currency', choices=('BTC', 'USDC'), action='append')
    parser.add_argument('--max-cache-mb', type=int, default=backtest_store.DEFAULT_CACHE_MAX_MB,
                        help='Teto do payload do cache em MiB; use zero para desativar o teto.')
    args = parser.parse_args()
    collect_history(path=args.db, start_ms=args.start, end_ms=args.end,
                    resolutions=tuple(args.resolution or REQUESTED_HISTORY_RESOLUTIONS),
                    markets=tuple(args.market or ('perpetual', 'options')),
                    currencies=tuple(args.currency or ('BTC', 'USDC')),
                    max_cache_mb=args.max_cache_mb)


if __name__ == '__main__':
    main()

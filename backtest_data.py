"""Aquisição histórica Deribit estrita, paginada e reutilizável pelo SQLite."""
from __future__ import annotations

import csv
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import threading
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen

from backtest_engine import RESOLUTIONS, validate_candle
from deribit_resolutions import (DERIBIT_RESOLUTIONS, MAX_BASE_CANDLES,
                                 floor_interval, interval_offset_seconds, interval_seconds)
from backtest_store import read_page, save_page


ROOT = Path(__file__).resolve().parent
SPOT_INSTRUMENT = 'BTC_USDC'
PUBLIC_URL = 'https://www.deribit.com/api/v2/public/'
MAX_RETRIES = 3
REQUEST_TIMEOUT = 20
_TRANSIENT_ERRORS = {10028, 10040, 10047, 13028}
_request_lock = threading.Lock()
_last_request = 0.0
_OPTION_NAME = re.compile(r'^(?:BTC(?:_USDC)?)-(?P<expiry>\d{1,2}[A-Z]{3}\d{2})-(?P<strike>\d+(?:\.\d+)?)-(?P<side>[PC])$')
_MONTHS = {'JAN': 1, 'FEB': 2, 'MAR': 3, 'APR': 4, 'MAY': 5, 'JUN': 6,
           'JUL': 7, 'AUG': 8, 'SEP': 9, 'OCT': 10, 'NOV': 11, 'DEC': 12}


class DataUnavailable(RuntimeError):
    pass


def _request(method: str, params: dict[str, Any]) -> Any:
    global _last_request
    if method not in {'get_delivery_prices', 'get_instruments', 'get_instrument', 'get_tradingview_chart_data'}:
        raise ValueError('Método público não permitido pelo coletor de backtest.')
    url = PUBLIC_URL + method + '?' + urlencode(params)
    last_error: Exception | None = None
    for attempt in range(MAX_RETRIES):
        with _request_lock:
            delay = 1.1 - (time.monotonic() - _last_request)
            if delay > 0:
                time.sleep(delay)
            _last_request = time.monotonic()
        try:
            with urlopen(url, timeout=REQUEST_TIMEOUT) as response:
                payload = json.load(response)
            if isinstance(payload, dict) and isinstance(payload.get('error'), dict):
                error = payload['error']
                last_error = DataUnavailable(f"Erro Deribit {method} ({error.get('code')}): {error.get('message', 'sem descrição')}.")
                if error.get('code') in _TRANSIENT_ERRORS and attempt + 1 < MAX_RETRIES:
                    time.sleep(1.5 * (2 ** attempt))
                    continue
                raise last_error
            if not isinstance(payload, dict) or payload.get('error') is not None or 'result' not in payload:
                raise DataUnavailable(f'Resposta Deribit inválida para {method}.')
            return payload['result']
        except HTTPError as exc:
            last_error = exc
            if exc.code not in {429, 500, 502, 503, 504} or attempt + 1 == MAX_RETRIES:
                break
        except (URLError, TimeoutError, OSError, json.JSONDecodeError, DataUnavailable) as exc:
            last_error = exc
            if isinstance(exc, DataUnavailable) or attempt + 1 == MAX_RETRIES:
                break
        time.sleep(1.5 * (2 ** attempt))
    raise DataUnavailable(f'Falha na consulta Deribit {method}: {last_error}') from last_error


def _validate_range(resolution: str, start_ms: int, end_ms: int) -> int:
    if resolution not in RESOLUTIONS or type(start_ms) is not int or type(end_ms) is not int or end_ms <= start_ms:
        raise ValueError('Intervalo histórico inválido.')
    step_ms = interval_seconds(resolution) * 1000
    offset_ms = interval_offset_seconds(resolution) * 1000
    if (start_ms - offset_ms) % step_ms or (end_ms - offset_ms) % step_ms:
        raise ValueError('Intervalo histórico precisa estar alinhado ao timeframe UTC.')
    latest_closed_end = floor_interval(time.time_ns() // 1_000_000, resolution)
    if end_ms > latest_closed_end:
        raise DataUnavailable('Data final inclui candle ainda não fechado; escolha até o último intervalo completo.')
    return step_ms


def _chart_page(market: str, instrument: str, resolution: str,
                start_ms: int, end_ms: int, *, db_path: str | Path | None = None,
                use_cache: bool = True, max_cache_bytes: int | None = None) -> dict[str, Any]:
    step_ms = _validate_range(resolution, start_ms, end_ms)
    if (market not in {'spot', 'perpetual', 'options'}
            or (market == 'spot' and instrument != SPOT_INSTRUMENT)
            or (market == 'perpetual' and instrument != 'BTC-PERPETUAL')):
        raise ValueError('Mercado ou instrumento histórico não permitido.')
    if use_cache:
        cached = read_page(market=market, instrument=instrument, resolution=resolution,
                           start_ms=start_ms, end_ms=end_ms, path=db_path)
        if cached is not None:
            return cached
    api_resolution, source_seconds, group_size, offset_seconds = DERIBIT_RESOLUTIONS[resolution]
    source_step_ms = source_seconds * 1000
    offset_ms = offset_seconds * 1000
    params = {'instrument_name': instrument, 'resolution': api_resolution,
              'start_timestamp': start_ms, 'end_timestamp': end_ms - 1}
    result = _request('get_tradingview_chart_data', params)
    if not isinstance(result, dict):
        raise DataUnavailable(f'Resposta de candles inválida para {instrument}.')
    if result.get('status') == 'no_data':
        if market in {'spot', 'perpetual'}:
            raise DataUnavailable(f'Deribit não disponibilizou candles {market} {instrument} em {start_ms}–{end_ms}.')
        page = {'status': 'unavailable', 'candles': [], 'source': 'Deribit TradingView chart',
                'version': 'no_data'}
        if use_cache:
            save_page(market=market, instrument=instrument, resolution=resolution,
                      start_ms=start_ms, end_ms=end_ms, source=page['source'], status='unavailable',
                      version=page['version'], candles=[], path=db_path,
                      max_cache_bytes=max_cache_bytes)
        return page
    arrays = [result.get(key) for key in ('ticks', 'open', 'high', 'low', 'close')]
    volume = result.get('volume')
    if result.get('status') != 'ok' or any(not isinstance(values, list) for values in arrays):
        raise DataUnavailable(f'Resposta OHLC incompleta para {instrument}.')
    if len({len(values) for values in arrays}) != 1:
        raise DataUnavailable(f'Arrays OHLC desalinhados para {instrument}.')
    if not isinstance(volume, list) or len(volume) != len(arrays[0]):
        raise DataUnavailable(f'Volume histórico ausente ou desalinhado para {instrument}; execução não comprovada.')
    source_candles = []
    seen = set()
    invalid_option_bars = 0
    for tick, open_, high, low, close, quantity in zip(*arrays, volume):
        if type(tick) is not int or (tick - offset_ms) % source_step_ms:
            raise DataUnavailable(f'Timestamp Deribit desalinhado para {instrument}.')
        if not start_ms <= tick < end_ms:
            continue
        if tick in seen:
            raise DataUnavailable(f'Deribit retornou candle duplicado para {instrument}.')
        seen.add(tick)
        values = [open_, high, low, close, quantity]
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) for value in values):
            raise DataUnavailable(f'Valor não numérico no candle de {instrument}.')
        if quantity < 0:
            raise DataUnavailable(f'OHLC ou volume fora do intervalo para {instrument}.')
        try:
            candle = validate_candle({'time': tick // 1000, 'open': open_, 'high': high,
                                      'low': low, 'close': close, 'volume': quantity})
        except ValueError as exc:
            if market in {'spot', 'perpetual'}:
                raise DataUnavailable(f'OHLC inválido para {instrument}: {exc}') from exc
            # A barra inválida permanece ausente: não executa nem marca posições,
            # mesmo que a API informe volume. O worker registra a lacuna ao usá-la.
            invalid_option_bars += 1
            continue
        source_candles.append(candle)
    source_candles.sort(key=lambda bar: bar['time'])
    if len({bar['time'] for bar in source_candles}) != len(source_candles):
        raise DataUnavailable(f'Deribit retornou candle duplicado para {instrument}.')

    grouped: dict[int, list[dict[str, Any]]] = {}
    for candle in source_candles:
        timestamp_ms = candle['time'] * 1000
        bucket = floor_interval(timestamp_ms, resolution)
        if start_ms <= bucket < end_ms:
            grouped.setdefault(bucket, []).append(candle)
    candles = []
    for bucket in sorted(grouped):
        group = grouped[bucket]
        if market in {'spot', 'perpetual'} and len(group) != group_size:
            raise DataUnavailable(f'Lacuna na série {market} {instrument}, intervalo {resolution}, início {bucket}.')
        aggregate = {'time': bucket // 1000, 'open': group[0]['open'],
                     'high': max(item['high'] for item in group),
                     'low': min(item['low'] for item in group),
                     'close': group[-1]['close'],
                     'volume': sum(item['volume'] for item in group)}
        candles.append(validate_candle(aggregate))
    candles.sort(key=lambda bar: bar['time'])
    # Spot and perpetual are continuous. Option intervals remain sparse when
    # there are no trades; missing option bars are never synthesized.
    if market in {'spot', 'perpetual'}:
        expected = (end_ms - start_ms) // step_ms
        if len(candles) != expected or any(candles[i]['time'] - candles[i - 1]['time'] != step_ms // 1000
                                           for i in range(1, len(candles))):
            raise DataUnavailable(f'Lacuna na série {market} {instrument} em {start_ms}–{end_ms}; período rejeitado.')
    version = str(result.get('status')) + ':' + str(result.get('last') or result.get('instrument_name') or instrument)
    if invalid_option_bars:
        version += f':excluded_invalid_ohlc:{invalid_option_bars}'
    if use_cache:
        save_page(market=market, instrument=instrument, resolution=resolution,
                  start_ms=start_ms, end_ms=end_ms, source='Deribit TradingView chart',
                  status='ok', version=version, candles=candles, path=db_path,
                  max_cache_bytes=max_cache_bytes)
    return {'status': 'ok', 'candles': candles, 'source': 'Deribit TradingView chart', 'version': version}


def iter_candle_pages(market: str, instrument: str, resolution: str,
                      start_ms: int, end_ms: int, *, db_path: str | Path | None = None,
                      use_cache: bool = True, max_cache_bytes: int | None = None):
    step_ms = _validate_range(resolution, start_ms, end_ms)
    group_size = DERIBIT_RESOLUTIONS[resolution][2]
    max_groups = max(1, MAX_BASE_CANDLES // group_size)
    max_span = max_groups * step_ms
    cursor = start_ms
    while cursor < end_ms:
        page_end = min(end_ms, cursor + max_span)
        page_end -= (page_end - cursor) % step_ms
        if page_end <= cursor:
            raise ValueError('Página histórica vazia.')
        yield cursor, page_end, _chart_page(market, instrument, resolution,
                                            cursor, page_end, db_path=db_path,
                                            use_cache=use_cache,
                                            max_cache_bytes=max_cache_bytes)
        cursor = page_end


def _parse_deribit_expiry(value: str) -> int:
    match = re.fullmatch(r'(\d{1,2})([A-Z]{3})(\d{2})', value)
    if not match or match.group(2) not in _MONTHS:
        raise ValueError('Vencimento inválido no nome Deribit.')
    day, month, year = int(match.group(1)), _MONTHS[match.group(2)], 2000 + int(match.group(3))
    try:
        return int(datetime(year, month, day, 8, tzinfo=timezone.utc).timestamp() * 1000)
    except ValueError as exc:
        raise ValueError('Vencimento inválido no nome Deribit.') from exc


def _parse_observed(value: str) -> int:
    normalized = value.strip().replace(' UTC', '+00:00').replace(' ', 'T', 1)
    instant = datetime.fromisoformat(normalized)
    if instant.tzinfo is None:
        raise ValueError('Data de observação sem fuso.')
    return int(instant.astimezone(timezone.utc).timestamp() * 1000)


def local_option_universe(path: str | Path | None = None) -> list[dict[str, Any]]:
    source = Path(path) if path else ROOT / 'deribit_todos_contratos.csv'
    if not source.is_file():
        return []
    found: dict[str, dict[str, Any]] = {}
    with source.open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        required = {'instrument_name', 'kind', 'data_publicacao_utc', 'data_vencimento_utc', 'strike', 'option_type'}
        if not reader.fieldnames or not required.issubset(reader.fieldnames):
            raise DataUnavailable('Cadastro local de contratos Deribit tem formato inválido.')
        for line_no, row in enumerate(reader, 2):
            if row.get('kind') != 'option':
                continue
            name = row.get('instrument_name', '')
            match = _OPTION_NAME.fullmatch(name)
            if not match:
                continue
            try:
                observed = _parse_observed(row['data_publicacao_utc'])
                expiry = _parse_deribit_expiry(match['expiry'])
                strike = float(match['strike'])
                side = 'put' if match['side'] == 'P' else 'call'
                currency = 'USDC' if '_USDC-' in name else 'BTC'
                if not math.isfinite(strike) or strike <= 0:
                    raise ValueError('strike inválido')
            except (ValueError, TypeError, OverflowError) as exc:
                raise DataUnavailable(f'Linha {line_no} inválida no cadastro local de opções: {exc}') from exc
            current = found.get(name)
            item = {'instrument_name': name, 'observed_ms': observed, 'expiration_ms': expiry,
                    'strike': strike, 'option_type': side, 'settlement_currency': currency,
                    'source': 'deribit_todos_contratos.csv'}
            if current is None or observed < current['observed_ms']:
                found[name] = item
    return sorted(found.values(), key=lambda item: (item['observed_ms'], item['expiration_ms'], item['strike'], item['instrument_name']))


def live_option_universe() -> list[dict[str, Any]]:
    """Consulta contratos ativos e expirados nos dois settlement currencies."""
    found = []
    errors = []
    for currency, required_prefix in (('BTC', 'BTC-'), ('USDC', 'BTC_USDC-')):
        for expired in ('false', 'true'):
            try:
                result = _request('get_instruments', {'currency': currency, 'kind': 'option', 'expired': expired})
            except DataUnavailable as exc:
                errors.append(exc)
                continue
            if not isinstance(result, list):
                errors.append(DataUnavailable(f'Catálogo Deribit de opções {currency} veio em formato inválido.'))
                continue
            for item in result:
                if not isinstance(item, dict) or not isinstance(item.get('instrument_name'), str):
                    continue
                name = item['instrument_name']
                if not name.startswith(required_prefix):
                    continue
                match = _OPTION_NAME.fullmatch(name)
                created = item.get('creation_timestamp')
                expiry, strike = item.get('expiration_timestamp'), item.get('strike')
                kind = item.get('option_type')
                if (not match or type(created) is not int or type(expiry) is not int
                        or item.get('settlement_currency') != currency
                        or isinstance(strike, bool) or not isinstance(strike, (int, float))):
                    continue
                found.append({'instrument_name': name, 'observed_ms': created,
                              'expiration_ms': expiry, 'strike': float(strike),
                              'option_type': kind, 'settlement_currency': item.get('settlement_currency'),
                              'contract_size': item.get('contract_size'), 'source': 'Deribit get_instruments'})
    if errors and not found:
        raise DataUnavailable(f'Catálogo Deribit de opções indisponível: {errors[-1]}')
    if errors:
        for item in found:
            item['catalog_incomplete'] = True
    return found


def instrument_metadata(name: str) -> dict[str, Any]:
    if not isinstance(name, str) or not _OPTION_NAME.fullmatch(name):
        raise ValueError('Instrumento de opção inválido.')
    result = _request('get_instrument', {'instrument_name': name})
    if not isinstance(result, dict) or result.get('instrument_name') != name:
        raise DataUnavailable(f'Metadados históricos indisponíveis para {name}.')
    size = result.get('contract_size')
    if isinstance(size, bool) or not isinstance(size, (int, float)) or not math.isfinite(size) or size <= 0:
        raise DataUnavailable(f'Multiplicador do contrato não confirmado para {name}.')
    currency = result.get('settlement_currency')
    if currency not in {'BTC', 'USDC'}:
        raise DataUnavailable(f'Moeda de liquidação inválida para {name}.')
    return {'instrument_name': name, 'contract_size': float(size), 'settlement_currency': currency,
            'creation_timestamp': result.get('creation_timestamp'),
            'expiration_timestamp': result.get('expiration_timestamp'),
            'strike': result.get('strike'), 'option_type': result.get('option_type')}


def delivery_price(expiration_ms: int, settlement_currency: str,
                   *, db_path: str | Path | None = None) -> float | None:
    """Obtém o preço oficial por data; ausência é pendência, nunca preço estimado."""
    if type(expiration_ms) is not int or settlement_currency not in {'BTC', 'USDC'}:
        raise ValueError('Parâmetros de liquidação inválidos.')
    date = datetime.fromtimestamp(expiration_ms / 1000, timezone.utc).date().isoformat()
    index_name = 'btc_usd' if settlement_currency == 'BTC' else 'btc_usdc'
    day = datetime.fromtimestamp(expiration_ms / 1000, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    start_ms = int(day.timestamp() * 1000)
    end_ms = start_ms + 86_400_000
    cached = read_page(market='delivery', instrument=index_name, resolution='1D',
                       start_ms=start_ms, end_ms=end_ms, path=db_path)
    if cached is not None:
        if cached['status'] == 'ok':
            rows = cached['candles']
            if len(rows) != 1 or rows[0].get('date') != date:
                raise DataUnavailable('Preço de liquidação armazenado inválido.')
            return float(rows[0]['delivery_price'])
    result = _request('get_delivery_prices', {'index_name': index_name, 'start_timestamp': expiration_ms,
                                              'end_timestamp': expiration_ms, 'offset': 0, 'count': 100})
    if not isinstance(result, dict) or not isinstance(result.get('data'), list) or type(result.get('records_total')) is not int:
        raise DataUnavailable('Resposta de preços oficiais de liquidação inválida.')
    matches = [row for row in result['data'] if isinstance(row, dict) and row.get('date') == date]
    if len(matches) != 1:
        return None
    value = matches[0].get('delivery_price')
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        return None
    save_page(market='delivery', instrument=index_name, resolution='1D',
              start_ms=start_ms, end_ms=end_ms, source='Deribit public/get_delivery_prices',
              status='ok', version=f'records_total:{result["records_total"]}',
              candles=[{'date': date, 'delivery_price': float(value)}], path=db_path)
    return float(value)


def option_universe() -> list[dict[str, Any]]:
    merged = {item['instrument_name']: item for item in local_option_universe()}
    for item in live_option_universe():
        current = merged.get(item['instrument_name'])
        if current is None or item['observed_ms'] < current['observed_ms']:
            merged[item['instrument_name']] = item
    return sorted(merged.values(), key=lambda item: (item['observed_ms'], item['expiration_ms'], item['strike']))
